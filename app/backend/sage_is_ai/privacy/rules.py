"""What to look for. Built-in detectors, admin regexes, and literal words.

A rule names a category (what the value is) and a strategy (what to do with
it): a shape-preserving pseudonym that reverses, a fixed literal that
reverses when unique, or a one-way redaction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A name a person gives for themselves: "my name is Ada Lovelace", "I'm Ada and…",
# "this is Ada from Acme". Only the `value` group is replaced, and only when a stop
# follows the capitalised words, so "I am Interested in Sage" is left alone. A name
# typed in lower case, or with no introduction, still goes out as typed (2026-12-07).
_NOT_NAMES = (
    "Not|Sure|Here|Back|Ready|Happy|Sorry|Fine|Good|Great|Done|Okay|Yes|No|Thanks|"
    "Interested|Looking|New|Just|Also|Still|Very|So|Sage|"
    "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    "January|February|March|April|May|June|July|August|September|October|November|December"
)
NAME_INTRO = (
    r"(?i:\b(?:my\s+name\s+is|my\s+name's|i\s+am|i'm|i’m|call\s+me|this\s+is)\s+)"
    r"(?!(?:" + _NOT_NAMES + r")\b)"
    r"(?P<value>[A-Z][a-zà-öø-ÿ'’-]+(?:\s[A-Z][a-zà-öø-ÿ'’-]+){0,2})"
    r"(?=\s*[,.!?;:)]|\s*$|\s+(?:and|from|at|with|here|of|on)\b)"
)

# name -> (category, pattern). Categories drive the fake's shape. A pattern with a
# `value` group has only that group replaced.
DETECTORS: dict[str, tuple[str, str]] = {
    "email": ("email", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    # NANP: optional +1, area code, exchange, line; spaces, dots, dashes, parens.
    "phone": (
        "phone",
        r"(?<![\d\w])(?:\+?1[ .\-]?)?\(?[2-9]\d{2}\)?[ .\-]?\d{3}[ .\-]?\d{4}(?![\d\w])",
    ),
    # International with a leading +, not +1.
    "phone_intl": (
        "phone",
        r"(?<![\d\w])\+(?!1(?:\D|$))\d{1,3}[ .\-]?(?:\d[ .\-]?){6,12}\d(?![\d\w])",
    ),
    "postal_ca": (
        "postal",
        r"\b[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][ \-]?\d[ABCEGHJ-NPRSTV-Z]\d\b",
    ),
    "postal_us": ("postal", r"\b\d{5}(?:-\d{4})?\b"),
    "card": ("card", r"\b(?:\d[ \-]?){13,18}\d\b"),
    "ip": ("ip", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "name_intro": ("name", NAME_INTRO),
}

DEFAULT_DETECTORS = {
    "email": True,
    "phone": True,
    "phone_intl": True,
    "postal_ca": True,
    "card": True,
    "postal_us": False,
    "ip": False,
    "name_intro": True,
}
DETECTOR_STRATEGY = {"card": "redact"}
STRATEGIES = ("pseudonym", "literal", "redact")
KINDS = ("detector", "regex", "literal")
# What the admin form may submit. "detector" is built-in only: its pattern is a
# key into DETECTORS, so accepting one from a form lets a crafted POST store a
# pattern that is not a key and KeyError on every chat thereafter.
FORM_KINDS = ("regex", "literal")


_NEVER = re.compile(r"(?!)")  # matches nothing, anywhere


@dataclass(frozen=True)
class Rule:
    name: str
    kind: str  # detector | regex | literal
    pattern: str
    category: str = "value"
    strategy: str = "pseudonym"
    replacement: str = ""
    enabled: bool = True
    order: int = 0

    def compiled(self) -> re.Pattern:
        if self.kind == "literal":
            return re.compile(
                r"(?<!\w)" + re.escape(self.pattern) + r"(?!\w)", re.IGNORECASE
            )
        if self.kind == "detector":
            known = DETECTORS.get(self.pattern)
            if known is None:
                # Belt and braces behind rules_from_config: an unknown detector
                # is dropped, never raised. This runs on every chat request.
                return _NEVER
            return re.compile(known[1])
        return re.compile(self.pattern, re.IGNORECASE)


@dataclass
class Hit:
    rule: str
    category: str
    count: int = 0


def rules_from_config(config: dict) -> list[Rule]:
    """Detectors the admin left on, then the admin's own rules, in their order."""
    rules = _detector_rules(config)
    for index, raw in enumerate(config.get("rules") or []):
        rule = _admin_rule(index, raw)
        if rule is not None:
            rules.append(rule)
    return rules


def _detector_rules(config: dict) -> list[Rule]:
    detectors = {**DEFAULT_DETECTORS, **(config.get("detectors") or {})}
    return [
        Rule(
            name=name,
            kind="detector",
            pattern=name,
            category=category,
            strategy=DETECTOR_STRATEGY.get(name, "pseudonym"),
            order=100,
        )
        for name, (category, _) in DETECTORS.items()
        if detectors.get(name)
    ]


def _admin_rule(index: int, raw: dict) -> Rule | None:
    """One stored rule, or None when it is off, empty, or names no detector."""
    if not raw.get("enabled", True) or not raw.get("pattern"):
        return None
    kind = raw.get("kind") if raw.get("kind") in KINDS else "literal"
    if kind == "detector" and raw["pattern"] not in DETECTORS:
        return None  # a stored detector naming no built-in pattern
    strategy = raw.get("strategy") if raw.get("strategy") in STRATEGIES else "pseudonym"
    replacement = (raw.get("replacement") or "").strip()
    if strategy == "literal" and not replacement:
        strategy = "pseudonym"  # nothing to replace with; mask rather than store ""
    return Rule(
        name=raw.get("name") or f"rule {index + 1}",
        kind=kind,
        pattern=raw["pattern"],
        category=raw.get("category") or ("name" if kind == "literal" else "value"),
        strategy=strategy,
        replacement=replacement,
        order=int(raw.get("order") or index),
    )


def hint_rules(hints) -> list[Rule]:
    """Known values a caller names per request: ``[{"kind": "surname", "value": "Silva"}]``."""
    rules = []
    for index, hint in enumerate(hints or []):
        value = str((hint or {}).get("value") or "").strip()
        if len(value) < 2:
            continue
        rules.append(
            Rule(
                name=f"hint:{index}",
                kind="literal",
                pattern=value,
                category=str(hint.get("kind") or "name"),
                order=-1,
            )
        )
    return rules
