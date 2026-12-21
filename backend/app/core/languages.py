"""Languages the server may translate between, and how to recognise their script.

Only a language listed here can be configured in `TRANSLATION_LANGUAGES`. Adding
one is a decision, not a setting: it needs native-speaker review of real
translations first (see docs/AI_ENGINEERING_UPGRADE_PLAN.md, section 5). Neither
English nor Hindi output has had that review yet, which is why translation is off
by default.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    code: str
    # For the prompt: the model is told the language and script, not a code.
    name: str
    script: str
    # One letter of the script. Used to check a translation is written in it.
    letter: re.Pattern[str]


TRANSLATABLE: dict[str, Language] = {
    "en": Language("en", "English", "Latin", re.compile(r"[A-Za-z]")),
    "hi": Language("hi", "Hindi", "Devanagari", re.compile(r"[\u0900-\u0963\u0966-\u097F]")),
}

_CODE = re.compile(r"[a-z]{2,3}")


def base(code: str | None) -> str | None:
    """`hi-IN`, `HI_in` or `hi` → `hi`. None for anything that is not a language code."""
    if not code:
        return None
    head = code.strip().lower().replace("_", "-").split("-", 1)[0]
    return head if _CODE.fullmatch(head) else None
