import httpx

from necli.core.ports.settings import SettingsPort
from necli.infrastructure.providers.base import normalize_proxy_url


async def transcribe_audio(*, settings: SettingsPort, api_key: str, filename: str, audio: bytes) -> str:
    """Send a recording to Groq and return its transcript"""
    proxy = normalize_proxy_url(proxy=str(settings.get(key="proxy", default="")))

    async with httpx.AsyncClient(timeout=60.0, proxy=proxy or None, trust_env=False) as client:
        response = await client.post(
            url="https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": "whisper-large-v3-turbo", "response_format": "json"},
            files={"file": (filename, audio)},
        )
        response.raise_for_status()
        payload = response.json()

    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise ValueError("Groq returned no transcript text")

    return payload["text"].strip()
