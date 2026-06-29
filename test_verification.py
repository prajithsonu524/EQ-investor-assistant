"""
Tests for the numeric grounding verifier (`verification.py`).

The headline test reconstructs the real TC7 failure: a reply that quotes Eva
Ibarra's (INV040) correct MOICs but fabricates the cost basis and current value
for two positions. The verifier must flag exactly the fabricated dollar figures
while leaving the genuine multiples untouched — i.e. it *would have caught* the
hallucination that manual testing surfaced.
"""

from __future__ import annotations

import warnings

warnings.filterwarnings("ignore")  # silence Streamlit bare-mode cache warnings

import dal
from verification import (
    collect_allowed_numbers,
    find_ungrounded_amounts,
    is_grounded,
)

EVA = "INV040"
INFERNA_SEED_ALLOC = "ALC0152"   # Eva: contributed 25,000 → 462,500, 18.50x
FORGECRAFT_SEED_ALLOC = "ALC0023"  # Eva: contributed 30,000 → 184,800, 6.16x


def _eva_positions() -> list[dict]:
    summary = dal.get_portfolio_summary(EVA)
    wanted = {INFERNA_SEED_ALLOC, FORGECRAFT_SEED_ALLOC}
    return [p for p in summary["positions"] if p["allocation_id"] in wanted]


# ---------------------------------------------------------------------------
# The TC7 regression: fabricated figures must be flagged
# ---------------------------------------------------------------------------

def test_tc7_fabricated_amounts_are_flagged():
    payloads = _eva_positions()
    assert len(payloads) == 2, "test anchors drifted from the dataset"

    # Verbatim shape of the real TC7 hallucination (deployed/value invented,
    # MOIC genuine). Numbers: 28,000 and 21,000 deployed are wrong (real: 25,000
    # and 30,000); 517,999.98 and 129,359.99 are deployed × MOIC, never a tool value.
    bad_reply = (
        "Inferna AI (Seed - ALC0152): Deployed USD 28,000.00, currently valued at "
        "USD 517,999.98 — a massive 18.50x MOIC.\n"
        "Forgecraft Robotics (Seed - ALC0023): Deployed USD 21,000.00, currently "
        "valued at USD 129,359.99 — a 6.16x MOIC."
    )

    ungrounded = find_ungrounded_amounts(bad_reply, *payloads)

    # Every fabricated money figure is caught.
    for fabricated in ("28,000.00", "517,999.98", "21,000.00", "129,359.99"):
        assert fabricated in ungrounded, f"verifier missed fabricated {fabricated}"

    # The genuine multiples are NOT flagged — they came straight from the tool.
    assert "18.50x" not in ungrounded
    assert "6.16x" not in ungrounded

    assert not is_grounded(bad_reply, *payloads)


# ---------------------------------------------------------------------------
# A faithful reply (quoting the *_display strings) must pass clean
# ---------------------------------------------------------------------------

def test_faithful_reply_is_grounded():
    payloads = _eva_positions()
    inferna = next(p for p in payloads if p["allocation_id"] == INFERNA_SEED_ALLOC)
    forge = next(p for p in payloads if p["allocation_id"] == FORGECRAFT_SEED_ALLOC)

    good_reply = (
        f"Your Inferna AI (Seed) position is now worth {inferna['current_value_display']} "
        f"on {inferna['contributed_display']} deployed — a {inferna['moic_display']} return.\n"
        f"Forgecraft Robotics (Seed) is worth {forge['current_value_display']} "
        f"on {forge['contributed_display']} — {forge['moic_display']}."
    )

    assert find_ungrounded_amounts(good_reply, *payloads) == []
    assert is_grounded(good_reply, *payloads)


# ---------------------------------------------------------------------------
# Verifier mechanics
# ---------------------------------------------------------------------------

def test_collect_allowed_parses_display_strings_and_raw():
    payload = {"current_value_display": "USD 462,500.00", "moic": 18.5, "id": "ALC0152"}
    allowed = collect_allowed_numbers(payload)
    assert 462500.0 in allowed
    assert 18.5 in allowed


def test_dates_and_ids_are_not_treated_as_amounts():
    # A reply citing a mark date and an allocation id must not raise false flags.
    payload = {"moic_display": "18.50x", "valuation_date": "2024-06-12"}
    reply = "Marked 18.50x as of 2024-06-12 (per ALC0152)."
    assert find_ungrounded_amounts(reply, payload) == []
