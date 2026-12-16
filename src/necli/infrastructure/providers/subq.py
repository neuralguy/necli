from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping, Sequence
from math import isfinite
from typing import Any

import httpx

from necli.core.models.decisions import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionError,
    DecisionImage,
    DecisionNotConfigured,
    DecisionQuestion,
    DecisionResult,
    DecisionState,
    ScoreAnswer,
    ScoreQuestion,
    YesNoAnswer,
    YesNoQuestion,
)
from necli.core.ports.decisions import SUBQ_API_KEY_SETTING
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.providers.base import normalize_proxy_url


def _encode_question(*, question: DecisionQuestion) -> dict[str, Any]:
    """Translate a decision question to its SubQ wire representation"""
    if isinstance(question, YesNoQuestion):
        criteria = {}

        if question.yes is not None:
            criteria["true"] = question.yes

        if question.no is not None:
            criteria["false"] = question.no

        payload = {"type": "noul", "instructions": question.instructions}

        if criteria:
            payload["criteria"] = criteria

        return payload

    if isinstance(question, ChoiceQuestion):
        return {
            "type": "choice", "instructions": question.instructions, "criteria": dict(question.options),
        }

    return {
        "type": "score", "instructions": question.instructions, "criteria": list(question.levels),
    }


def _number(*, value: Any) -> float:
    """Read a finite JSON number without accepting booleans as numbers"""
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Expected a finite number")

    return float(value)


def _probability(*, value: Any) -> float:
    """Read a probability in the closed unit interval"""
    number = _number(value=value)

    if not 0 <= number <= 1:
        raise ValueError("Expected a probability")

    return number


def _decode_answer(*, answer: dict[str, Any], question: DecisionQuestion) -> DecisionAnswer:
    """Decode an answer of the same kind as its question"""
    if isinstance(question, YesNoQuestion) and answer["type"] == "noul":
        return YesNoAnswer(probability=_probability(value=answer["noul"]))

    if isinstance(question, ChoiceQuestion) and answer["type"] == "choice":
        choice = answer["choice"]
        probabilities = answer["probabilities"]

        if choice not in question.options or probabilities.keys() != question.options.keys():
            raise ValueError("Unexpected choice options")

        return ChoiceAnswer(
            choice=choice,
            confidence=_probability(value=answer["confidence"]),
            probabilities={key: _probability(value=value) for key, value in probabilities.items()},
        )

    if isinstance(question, ScoreQuestion) and answer["type"] == "score":
        levels = {str(index) for index in range(len(question.levels))}
        score = _number(value=answer["score"])
        legend = answer["legend"]
        probabilities = answer["probabilities"]

        if (
            legend.keys() != levels
            or probabilities.keys() != levels
            or not 0 <= score <= len(levels) - 1
        ):
            raise ValueError("Unexpected score levels")

        return ScoreAnswer(
            score=score,
            confidence=_probability(value=answer["confidence"]),
            legend=legend,
            probabilities={key: _probability(value=value) for key, value in probabilities.items()},
        )

    raise ValueError("Answer type does not match its question")


def _decode_result(*, response: httpx.Response, questions: Mapping[str, DecisionQuestion]) -> DecisionResult:
    """Require a valid answer for every submitted question"""
    try:
        body = response.json()
        answers = body["answers"]
        model = body["model"]
        input_tokens = body["usage"]["input_tokens"]

        if (
            answers.keys() != questions.keys()
            or not isinstance(model, str)
            or type(input_tokens) is not int
            or input_tokens < 0
        ):
            raise ValueError("Missing answers or invalid model metadata")

        return DecisionResult(
            answers={
                name: _decode_answer(answer=answers[name], question=question)
                for name, question in questions.items()
            },
            model=model,
            input_tokens=input_tokens,
        )
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as error:
        raise DecisionError(message="SubQ returned an invalid decision response") from error


class SubQDecisionService:
    """Use SubQ Snap for independent decisions with current runtime settings"""

    def __init__(self, *, settings: SettingsPort) -> None:
        """Bind the settings that supply credentials and the global proxy"""
        self._settings = settings

    def _api_key(self) -> str:
        """Read the current API key for this runtime"""
        return str(self._settings.get(key=SUBQ_API_KEY_SETTING, default="") or "").strip()

    def is_configured(self) -> bool:
        """Report whether an API key is present without checking it remotely"""
        return bool(self._api_key())

    async def decide(
        self,
        *,
        state: DecisionState,
        questions: Mapping[str, DecisionQuestion],
        images: Sequence[DecisionImage] = (),
    ) -> DecisionResult:
        """Make one Decisions API request without retries or fallback"""
        api_key = self._api_key()

        if not api_key:
            raise DecisionNotConfigured(message="SubQ API key is not configured")

        if not api_key.isascii() or not api_key.isprintable() or " " in api_key:
            raise DecisionError(message="SubQ API key is not a valid bearer token")

        payload = {
            "model": "subq-snap-1.3",
            "state": state,
            "questions": {
                name: _encode_question(question=question) for name, question in questions.items()
            },
        }

        if images:
            payload["images"] = [
                {
                    "mediaType": image.media_type,
                    "base64": b64encode(s=image.data).decode(encoding="ascii"),
                }
                for image in images
            ]

        try:
            proxy = normalize_proxy_url(proxy=str(self._settings.get(key="proxy", default="") or ""))

            async with httpx.AsyncClient(timeout=60.0, proxy=proxy or None, trust_env=False) as client:
                response = await client.post(
                    url="https://api.subq.ai/v1/systemone",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
                response.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise DecisionError(
                message=f"SubQ decision request failed (HTTP {status})", status_code=status,
            ) from error
        except httpx.TimeoutException as error:
            raise DecisionError(message="SubQ decision request timed out") from error
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
            raise DecisionError(message="Could not send SubQ decision request") from error

        return _decode_result(response=response, questions=questions)
