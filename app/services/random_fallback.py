"""Untrusted random answer selection after exhausted model attempts."""
import secrets
from collections.abc import Callable
from typing import Any


async def selectRandomFallbackOption(question: dict, session: Any,
                                     randbelow: Callable[[int], int] = secrets.randbelow) -> dict:
    options = question.get("options") if isinstance(question, dict) else None
    if not isinstance(options, list) or not options or any(not isinstance(x, str) or not x.strip() for x in options):
        return {"success": False, "reason": "no_valid_options"}
    index = randbelow(len(options))
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(options):
        return {"success": False, "reason": "invalid_random_index"}
    answer = options[index]
    try:
        await session.fill(question, answer)
        verified = await session.matches(question, answer)
    except Exception as exc:
        # FrameChanged is propagated for existing frame-recovery behavior.
        if type(exc).__name__ == "FrameChanged":
            raise
        return {"success": False, "reason": "browser_selection_failed"}
    if not verified:
        return {"success": False, "reason": "selection_not_verified"}
    return {"success": True, "index": index, "option_count": len(options), "answer": answer}
