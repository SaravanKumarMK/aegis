"""Build the runtime LLM from settings or the environment.

Returns ``None`` when no key is configured; callers then fail honestly
("the model is unavailable") instead of inventing output.
"""

from __future__ import annotations

import os

from aegis.llm.base import LLM
from aegis.llm.gemini import GeminiLLM

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_FALLBACK_MODEL = "gemini-4-hydrogen"


def _value(settings: object | None, attr: str, *env: str) -> str:
    raw = getattr(settings, attr, None) if settings is not None else None
    reveal = getattr(raw, "get_secret_value", None)  # pydantic SecretStr, duck-typed
    if callable(reveal):
        raw = reveal()
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    for name in env:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def build_llm(settings: object | None = None) -> LLM | None:
    key = _value(settings, "gemini_api_key", "GEMINI_API_KEY", "GOOGLE_API_KEY")
    if not key:
        return None
    model = _value(settings, "gemini_model", "AEGIS_GEMINI_MODEL") or DEFAULT_MODEL
    fallback = (
        _value(settings, "gemini_fallback_model", "AEGIS_GEMINI_FALLBACK_MODEL")
        or DEFAULT_FALLBACK_MODEL
    )
    return GeminiLLM(api_key=key, model=model, fallback_model=fallback)
