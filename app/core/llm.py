"""Lazy Gemini client: importing this module loads no credentials or SDK."""

from functools import lru_cache
from typing import Any


def get_llm_settings() -> Any:
    from app.core.config import settings

    return settings


@lru_cache(maxsize=1)
def get_llm() -> Any:
    from langchain_google_genai import ChatGoogleGenerativeAI

    settings = get_llm_settings()
    primary = getattr(settings, "llm_model", "gemini-3-flash-preview")
    fallbacks = [
        m.strip()
        for m in str(getattr(settings, "llm_fallback_models", "") or "").split(",")
        if m.strip() and m.strip() != primary
    ]

    def build(model: str) -> Any:
        # Keep the small response budget available for survey answer JSON. Other
        # configurable models may not support this Gemini-specific parameter.
        model_options = {"thinking_budget": 0} if "gemini-2.5-flash" in model else {}
        return ChatGoogleGenerativeAI(
            model=model,
            google_api_key=settings.google_api_key,
            temperature=0.3,
            max_output_tokens=2048,
            timeout=getattr(settings, "llm_timeout_seconds", 45),
            max_retries=0,  # The answering service owns the bounded retry budget.
            # Newer Gemini models wrap JSON in markdown fences unless JSON mode is
            # requested; the answer parser deliberately rejects fences.
            response_mime_type="application/json",
            **model_options,
        )

    llm = build(primary)
    if fallbacks:
        # Free-tier quotas are per model, so a 429 on one model can still be
        # served by the next one.
        llm = llm.with_fallbacks([build(m) for m in fallbacks])
    return llm
