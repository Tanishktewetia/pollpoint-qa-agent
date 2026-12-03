"""Deterministic, account-scoped survey answer fingerprints."""
import hashlib
import json
import re
import unicodedata
from typing import Any


def normalize_question(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("Question text must be a string.")
    value = unicodedata.normalize("NFKC", text).casefold()
    # Preserve apostrophes, hyphens, numbers, signs, units and negations.
    value = re.sub(r"[.!?,;:‘’“”\"`]+", " ", value)
    return " ".join(value.split())


def stable_fingerprint(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def question_fingerprint(text: str, context_text: str = "") -> str:
    # Survey stems/instructions may affect what an otherwise identical label means.
    return stable_fingerprint({"question": normalize_question(text), "context": normalize_question(context_text)})


def options_fingerprint(options: list[str]) -> str:
    normalized = [" ".join(unicodedata.normalize("NFKC", str(item)).casefold().split()) for item in options]
    return stable_fingerprint(normalized)


def context_fingerprint(profile: dict, answer_policy: dict) -> str:
    return stable_fingerprint({"profile": profile, "answer_policy": answer_policy})
