"""
Numeric grounding verification for the EquiTie Investor Assistant.

The deterministic tools in `dal.py` are correct; the residual risk is the
*narration*. A model can quote a real MOIC, a real allocation ID and a real
mark date, yet still state a fabricated dollar figure — the TC7 failure, where
the assistant took a correct 18.50x multiple, invented a cost basis, and
multiplied the two to produce a "current value" that never came from a tool.

`find_ungrounded_amounts` extracts the financial figures a reply states
(currency amounts, multiples like "18.50x", percentages) and checks each one
appears in the tool output that produced the reply. Anything not found is an
ungrounded number — a hallucination — and is returned for an eval harness or a
runtime guard to act on.

This is intentionally lenient on tiny rounding differences and strict on the
large deviations that fabrication produces.
"""

from __future__ import annotations

import re
from typing import Any

# A currency amount: either thousands-separated (25,000 / 1,173,187.00) or a
# plain decimal with two fractional digits (19000.00). Bare integers are NOT
# matched on purpose — that excludes dates, IDs, unit counts and "3 rounds".
_MONEY_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}")
# A multiple: "18.50x", "2.94×".
_MULTIPLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[x×]")
# A percentage: "2.00%".
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _parse_num(token: str) -> float:
    return float(token.replace(",", ""))


def collect_allowed_numbers(payload: Any) -> set[float]:
    """
    Recursively gather every numeric value a reply is allowed to quote from a
    tool payload — raw ints/floats and the numbers embedded in `_display`
    strings ("USD 462,500.00" → 462500.0, "18.50x" → 18.5).
    """
    allowed: set[float] = set()

    def walk(node: Any) -> None:
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)):
            allowed.add(float(node))
        elif isinstance(node, str):
            for m in _MONEY_RE.findall(node):
                allowed.add(_parse_num(m))
            for m in _MULTIPLE_RE.findall(node):
                allowed.add(float(m))
            for m in _PERCENT_RE.findall(node):
                allowed.add(float(m))
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)

    walk(payload)
    return allowed


def _reply_tokens(text: str) -> list[tuple[str, float]]:
    """Extract (original_text, value) pairs for every financial figure in *text*."""
    tokens: list[tuple[str, float]] = []
    for m in _MONEY_RE.finditer(text):
        tokens.append((m.group(0), _parse_num(m.group(0))))
    for m in _MULTIPLE_RE.finditer(text):
        tokens.append((m.group(0), float(m.group(1))))
    for m in _PERCENT_RE.finditer(text):
        tokens.append((m.group(0), float(m.group(1))))
    return tokens


def find_ungrounded_amounts(
    reply: str,
    *payloads: Any,
    tol_floor: float = 0.5,
    rel_tol: float = 1e-3,
) -> list[str]:
    """
    Return the financial figures stated in *reply* that do not match any number
    in the tool *payloads*. An empty list means every quoted figure is grounded.

    A figure matches if it is within `max(tol_floor, |allowed| * rel_tol)` of an
    allowed value — generous enough to absorb display rounding, strict enough
    that a fabricated amount (off by thousands) is always caught.
    """
    allowed: set[float] = set()
    for payload in payloads:
        allowed |= collect_allowed_numbers(payload)

    ungrounded: list[str] = []
    seen: set[str] = set()
    for token, value in _reply_tokens(reply):
        if any(abs(value - a) <= max(tol_floor, abs(a) * rel_tol) for a in allowed):
            continue
        if token not in seen:
            seen.add(token)
            ungrounded.append(token)
    return ungrounded


def is_grounded(reply: str, *payloads: Any) -> bool:
    """True if every financial figure in *reply* is traceable to the payloads."""
    return not find_ungrounded_amounts(reply, *payloads)
