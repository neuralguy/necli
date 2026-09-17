"""Configure and evaluate persistent interactive goals

Classes:
    Goal: Stores the active goal text and evaluator model
    GoalEvaluation: Stores one evaluator verdict and report

Functions:
    _available_models: Returns models from every enabled provider with display metadata
    _resolve_saved_model: Resolves the previous evaluator model or the active model fallback
    configure_goal: Opens evaluator selection and goal text input without starting agent work
    evaluate_goal: Runs one read-only evaluator against the active goal and workspace
"""

from __future__ import annotations

from dataclasses import dataclass

import config
from agent.subagents import SubagentOrchestrator, SubagentTask
from apis.agent_adapter import ApiSession
from apis.config import get_provider_balance
from apis.models import ApiModelInfo
from apis.registry import get_definitions
from commands.menus._style import card_menu
from config.i18n import t as tr
from config.settings import set_value
from prompts.goal import build_goal_evaluation_prompt
from ui.agent.subagent_view import SubagentBuffer
from ui.menu import select_api_model_menu
from ui.overlays import ask_text


@dataclass(frozen=True, slots=True)
class Goal:
    """Store the active goal text and evaluator model"""

    text: str
    provider_id: str
    model_id: str
    model_label: str


@dataclass(frozen=True, slots=True)
class GoalEvaluation:
    """Store one evaluator verdict and report"""

    verdict: str
    report: str


def _available_models() -> tuple[list[ApiModelInfo], list[str], list[str]]:
    """Return models from every enabled provider with display metadata"""
    definitions = get_definitions()
    active_provider = config.get_active_api()
    provider_ids: list[str] = []

    if active_provider:
        provider_ids.append(active_provider)

    provider_ids.extend(
        provider_id
        for provider_id, definition in definitions.items()
        if provider_id != active_provider and definition.enabled
    )
    models: list[ApiModelInfo] = []
    providers: list[str] = []
    labels: list[str] = []

    for provider_id in provider_ids:
        definition = definitions.get(provider_id)

        if definition is None or not definition.enabled:
            continue

        balance = get_provider_balance(provider_id=provider_id)

        if balance:
            provider_label = f"{definition.name} · {balance:g}$"
        else:
            provider_label = definition.name

        for model in definition.models:
            models.append(model)
            providers.append(provider_id)
            labels.append(provider_label)

    return models, providers, labels


def _resolve_saved_model() -> tuple[str, str, str] | None:
    """Resolve the previous evaluator model when it remains available"""
    provider_id = str(config.get(key="goal_provider", default=""))
    model_id = str(config.get(key="goal_model", default=""))

    if not provider_id or not model_id:
        return None

    definition = get_definitions().get(provider_id)

    if definition is None or not definition.enabled:
        return None

    model = definition.get_model_info(model_id=model_id)

    if model is None:
        return None

    return provider_id, model_id, f"{definition.name} / {model.display_name}"


async def configure_goal() -> Goal | None:
    """Open evaluator selection and goal text input without starting agent work"""
    saved = _resolve_saved_model()
    items: list[dict] = []

    if saved is not None:
        items.append(
            {
                "label": saved[2],
                "hint": tr(key="goal.previous_model_hint"),
                "active": True,
            }
        )

    items.append(
        {
            "label": tr(key="goal.choose_model"),
            "hint": tr(key="goal.choose_model_hint"),
            "action": True,
        }
    )
    choice = await card_menu(items=items, title=tr(key="goal.model_title"))

    if choice is None:
        return None

    if saved is not None and choice == 0:
        provider_id, model_id, model_label = saved
    else:
        models, providers, labels = _available_models()

        if not models:
            return None

        if saved is not None:
            current_id = saved[1]
        else:
            current_id = ""

        model_choice = await select_api_model_menu(
            api_models=models,
            current_id=current_id,
            group_labels=labels,
            title=tr(key="goal.model_title"),
        )

        if model_choice is None:
            return None

        provider_id = providers[model_choice]
        model_id = models[model_choice].id
        model_label = f"{labels[model_choice].split(' · ', 1)[0]} / {models[model_choice].display_name}"

    text = await ask_text(label=tr(key="goal.input_label"))

    if text is None or not text.strip():
        return None

    set_value(key="goal_provider", value=provider_id)
    set_value(key="goal_model", value=model_id)
    return Goal(
        text=" ".join(text.split()),
        provider_id=provider_id,
        model_id=model_id,
        model_label=model_label,
    )


async def evaluate_goal(
    goal: Goal,
    *,
    working_dir: str,
    assistant_result: str,
    buffer: SubagentBuffer | None = None,
) -> GoalEvaluation:
    """Run one read-only evaluator against the active goal and workspace"""
    orchestrator = SubagentOrchestrator(
        model=goal.model_id,
        working_dir=working_dir,
        isolate=False,
        api_session=ApiSession(
            provider_id=goal.provider_id,
            model_id=goal.model_id,
        ),
        buffers=[buffer] if buffer is not None else None,
    )
    results = await orchestrator.run(
        tasks=[
            SubagentTask(
                prompt=build_goal_evaluation_prompt(
                    goal=goal.text,
                    assistant_result=assistant_result,
                ),
                role="verifier",
                model_route="main",
                phase="Goal",
                label="Review",
            )
        ]
    )
    if not results:
        raise RuntimeError("goal evaluator returned no result")

    result = results[0]

    if result.error is not None:
        raise RuntimeError(result.error)

    report = result.response.strip()

    if report:
        first_line = report.splitlines()[0].strip().upper()
    else:
        first_line = ""

    if first_line == "VERDICT: PASS":
        verdict = "PASS"
    elif first_line == "VERDICT: FAIL":
        verdict = "FAIL"
    elif first_line == "VERDICT: BLOCKED":
        verdict = "BLOCKED"
    else:
        verdict = "BLOCKED"
        report = f"VERDICT: BLOCKED\n\n{tr(key='goal.invalid_verdict')}\n\n{report}".rstrip()

    return GoalEvaluation(verdict=verdict, report=report)
