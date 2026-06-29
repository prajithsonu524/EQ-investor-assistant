"""
Verification suite for the EquiTie Investor Assistant data access layer.

These tests are the project's "false-confidence" guard: the assistant is only
as trustworthy as the deterministic numbers underneath it, so every financial
edge case the Dataset Guide calls out has an assertion here. Anchors (investor
and deal IDs) were looked up directly from the CSVs, not guessed.

Run:
    pytest -q

Notes
-----
- These call the real `dal` functions against the real `data/` CSVs.
- Streamlit's `@st.cache_data` emits "No runtime found" warnings when invoked
  outside a Streamlit process. They are harmless; filtered below for clean output.
"""

from __future__ import annotations

import warnings

import pandas as pd
import pytest

warnings.filterwarnings("ignore")  # silence Streamlit bare-mode cache warnings

import dal
from tools import InvestorToolSet

# ---------------------------------------------------------------------------
# Ground-truth anchors (verified against the CSV dataset)
# ---------------------------------------------------------------------------

ZERO_HOLDINGS = ["INV022", "INV023"]          # Henrik Sorensen, Lara Greco
PENDING_INVESTOR = "INV021"                    # Grace Okafor — KYC pending, unfunded
MULTI_ROUND_INVESTOR = "INV001"               # Idris Olawale — in ≥2 Forgecraft rounds
FORGECRAFT_DEALS = {"DEAL001", "DEAL002", "DEAL003"}  # Seed / Series A / Series B

WRITEOFF_DEAL = "DEAL008"                       # Yappio — Written Off
WRITEOFF_INVESTOR = "INV010"
EXIT_DEAL = "DEAL007"                           # Helianthe Energy — Exited
EXIT_INVESTOR = "INV011"
TALLYBOOK_DEAL = "DEAL020"                      # partial secondary (30% sold)
TALLYBOOK_INVESTOR = "INV013"
DOWNROUND_DEAL = "DEAL010"                      # Qubrium Series B — mark below entry

FX_TO_USD = {"USD": 1.0, "GBP": 1.35, "EUR": 1.09, "AED": 0.2723}


# ---------------------------------------------------------------------------
# FX correctness
# ---------------------------------------------------------------------------

def test_fx_direct_to_usd():
    assert dal.convert(100.0, "GBP", "USD") == pytest.approx(135.0)
    assert dal.convert(100.0, "EUR", "USD") == pytest.approx(109.0)
    assert dal.convert(100.0, "USD", "USD") == 100.0


def test_fx_cross_pair_routes_via_usd():
    # 100 GBP -> USD -> EUR should equal (100 * 1.35) / 1.09
    expected = (100.0 * FX_TO_USD["GBP"]) / FX_TO_USD["EUR"]
    assert dal.convert(100.0, "GBP", "EUR") == pytest.approx(expected)


def test_fx_round_trip_is_stable():
    for ccy in ("GBP", "EUR", "AED"):
        there = dal.convert(1000.0, "USD", ccy)
        back = dal.convert(there, ccy, "USD")
        assert back == pytest.approx(1000.0, rel=1e-9)


# ---------------------------------------------------------------------------
# Edge case: newly-onboarded, zero holdings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("investor_id", ZERO_HOLDINGS)
def test_zero_holdings(investor_id):
    summary = dal.get_portfolio_summary(investor_id)
    assert summary["zero_holdings"] is True
    assert summary["portfolio_moic"] is None
    assert summary["positions"] == []
    assert dal.get_upcoming_obligations(investor_id)["total_obligations_rc"] == 0
    assert dal.get_transaction_history(investor_id)["transactions"] == []


# ---------------------------------------------------------------------------
# Edge case: pending / unfunded commitment (no deployed capital)
# ---------------------------------------------------------------------------

def test_pending_unfunded_commitment():
    summary = dal.get_portfolio_summary(PENDING_INVESTOR)
    # Has an allocation but nothing contributed -> MOIC undefined, not zero.
    assert summary["zero_holdings"] is False
    assert summary["total_contributed_rc"] == 0
    assert summary["portfolio_moic"] is None


# ---------------------------------------------------------------------------
# Edge case: same company across multiple rounds must aggregate by company_id
# ---------------------------------------------------------------------------

def test_multi_round_company_aggregation():
    summary = dal.get_portfolio_summary(MULTI_ROUND_INVESTOR)
    forgecraft = [
        c for c in summary["company_positions"]
        if "Forgecraft" in str(c["company_name"])
    ]
    assert len(forgecraft) == 1, "Forgecraft must collapse to ONE company row"
    fc = forgecraft[0]
    assert fc["num_deals"] >= 2
    # rounds string lists the distinct rounds held
    assert any(r in fc["rounds"] for r in ("Seed", "Series A", "Series B"))


# ---------------------------------------------------------------------------
# Edge case: write-off -> current value 0, loss reflected
# ---------------------------------------------------------------------------

def test_writeoff_current_value_zero():
    dd = dal.get_deal_deep_dive(WRITEOFF_INVESTOR, WRITEOFF_DEAL)
    assert dd["current_value_rc"] == 0
    # A written-off position with contributed capital is a loss: MOIC < 1
    if dd["moic"] is not None:
        assert dd["moic"] < 1.0


# ---------------------------------------------------------------------------
# Edge case: exit -> current value 0 but realised distributions exist; MOIC counts them
# ---------------------------------------------------------------------------

def test_exit_value_zero_but_moic_includes_distributions():
    dd = dal.get_deal_deep_dive(EXIT_INVESTOR, EXIT_DEAL)
    assert dd["current_value_rc"] == 0
    assert dd["realised_net_rc"] is not None and dd["realised_net_rc"] > 0
    assert dd["distributions"], "exited deal must have distribution rows"
    # MOIC is driven entirely by realised proceeds here
    assert dd["moic"] == pytest.approx(dd["dpi"])


# ---------------------------------------------------------------------------
# Edge case: partial secondary -> realised AND unrealised coexist on one allocation
# ---------------------------------------------------------------------------

def test_partial_secondary_coexistence():
    dd = dal.get_deal_deep_dive(TALLYBOOK_INVESTOR, TALLYBOOK_DEAL)
    assert dd["current_value_rc"] is not None and dd["current_value_rc"] > 0
    assert dd["realised_net_rc"] is not None and dd["realised_net_rc"] > 0
    # MOIC must equal DPI (realised) + RVPI (unrealised) within rounding
    assert dd["moic"] == pytest.approx(dd["dpi"] + dd["rvpi"], rel=1e-3)


# ---------------------------------------------------------------------------
# Edge case: down round -> a later mark below entry is visible in history
# ---------------------------------------------------------------------------

def test_down_round_history_has_markdown():
    val = dal.load_valuations()
    deal_marks = val[val["deal_id"] == DOWNROUND_DEAL]
    assert (deal_marks["multiple_vs_entry"] < 1.0).any(), \
        "Qubrium Series B should show a mark below entry"


# ---------------------------------------------------------------------------
# Portfolio-level MOIC / DPI / RVPI invariants
# ---------------------------------------------------------------------------

def test_portfolio_moic_identity():
    s = dal.get_portfolio_summary(MULTI_ROUND_INVESTOR)
    expected = (s["total_current_value_rc"] + s["total_realised_net_rc"]) / s["total_contributed_rc"]
    assert s["portfolio_moic"] == pytest.approx(expected, rel=1e-4)
    # MOIC = DPI + RVPI must hold
    assert s["portfolio_moic"] == pytest.approx(s["portfolio_dpi"] + s["portfolio_rvpi"], rel=1e-4)


# ---------------------------------------------------------------------------
# Obligations: structuring fees are NOT a forward obligation
# ---------------------------------------------------------------------------

def test_obligations_exclude_structuring_fees():
    investors = dal.load_investors()["investor_id"].tolist()
    for investor_id in investors:
        obligations = dal.get_upcoming_obligations(investor_id)
        for fee in obligations["fees"]:
            assert fee["type"] != "Structuring Fee", \
                f"{investor_id}: structuring fee leaked into obligations"
            assert fee["type"] in ("Management Fee", "Admin Fee")


# ---------------------------------------------------------------------------
# Fee breakdown: effective rates never exceed the deal standard
# ---------------------------------------------------------------------------

def test_effective_fees_never_exceed_standard():
    breakdown = dal.get_fee_breakdown(MULTI_ROUND_INVESTOR)
    for row in breakdown["fee_summary"]:
        if row["effective_mgmt_fee_pct"] is not None and not pd.isna(row["effective_mgmt_fee_pct"]):
            assert row["effective_mgmt_fee_pct"] <= row["std_mgmt_fee_pct"] + 1e-9
        if row["effective_performance_fee_pct"] is not None and not pd.isna(row["effective_performance_fee_pct"]):
            assert row["effective_performance_fee_pct"] <= row["std_performance_fee_pct"] + 1e-9


# ---------------------------------------------------------------------------
# Security boundary: the toolset cannot be steered to another investor's data
# ---------------------------------------------------------------------------

def test_tools_are_investor_scoped_and_idor_safe():
    toolset = InvestorToolSet(session_investor_id="INV001")

    # No LLM-facing tool except the deep dive accepts ANY argument, and none
    # accepts investor_id — the model cannot request another LP's data.
    for tool in toolset.as_genai_tools():
        for decl in tool.function_declarations:
            props = (decl.parameters.properties or {}) if decl.parameters else {}
            assert "investor_id" not in props, f"{decl.name} exposes investor_id!"
            if decl.name != "get_my_deal_deep_dive":
                assert not props, f"{decl.name} should be zero-argument"

    # Unknown tool names fail safe (returned as error JSON, never raised).
    result = toolset.dispatch("get_other_investor_data", {})
    assert "error" in result


def test_tool_results_are_scoped_to_session_investor():
    import json
    toolset = InvestorToolSet(session_investor_id="INV001")
    profile = json.loads(toolset.get_my_investor_profile())
    assert profile["investor_id"] == "INV001"


# ---------------------------------------------------------------------------
# Quote-verbatim display strings: present, correctly formatted, and consistent
# with the raw figures the model is forbidden from recomputing.
# ---------------------------------------------------------------------------

def test_portfolio_summary_exposes_display_strings():
    s = dal.get_portfolio_summary(MULTI_ROUND_INVESTOR)
    rc = s["reporting_currency"]

    # Totals carry pre-formatted strings in the reporting currency.
    assert s["total_contributed_display"] == f"{rc} {s['total_contributed_rc']:,.2f}"
    assert s["total_current_value_display"] == f"{rc} {s['total_current_value_rc']:,.2f}"
    assert s["portfolio_moic_display"] == f"{s['portfolio_moic']:.2f}x"

    # Every position exposes display strings consistent with its raw numbers.
    for pos in s["positions"]:
        assert pos["current_value_display"] == f"{rc} {pos['current_value_rc']:,.2f}"
        assert pos["contributed_display"] == f"{rc} {pos['contributed_rc']:,.2f}"
        if pos["moic"] is not None:
            assert pos["moic_display"] == f"{pos['moic']:.2f}x"
        # No raw currency symbol may leak into a display string (Streamlit LaTeX guard).
        assert "$" not in pos["current_value_display"]


def test_deep_dive_display_matches_raw():
    dd = dal.get_deal_deep_dive(EXIT_INVESTOR, EXIT_DEAL)
    rc = dd["reporting_currency"]
    assert dd["current_value_display"] == f"{rc} {dd['current_value_rc']:,.2f}"
    if dd["moic"] is not None:
        assert dd["moic_display"] == f"{dd['moic']:.2f}x"


def test_display_strings_never_use_currency_symbol():
    # Sweep every investor's main payloads: no "$" anywhere a model would quote.
    for investor_id in (MULTI_ROUND_INVESTOR, EXIT_INVESTOR, WRITEOFF_INVESTOR):
        s = dal.get_portfolio_summary(investor_id)
        blob = repr(s)
        assert "$" not in blob, f"currency symbol leaked for {investor_id}"


# ---------------------------------------------------------------------------
# Sector concentration (value-weighted) is deterministic, grounded, and ordered
# — so the model never has to sum or rank sectors itself.
# ---------------------------------------------------------------------------

SECTOR_INVESTOR = "INV058"  # Maya Eriksson — multi-sector, Robotics-heavy


def test_sector_concentration_is_grounded_and_ordered():
    s = dal.get_portfolio_summary(SECTOR_INVESTOR)
    sc = s["sector_concentration"]
    assert sc, "expected a value-weighted sector breakdown"

    # Descending by share of value.
    pcts = [row["pct_of_value"] for row in sc]
    assert pcts == sorted(pcts, reverse=True)

    # Top sector by value is Robotics, second is Logistics (the TC6 ground truth).
    assert sc[0]["sector"] == "Robotics / Automation"
    assert sc[1]["sector"] == "Logistics / Supply"

    # Percentages account for the whole live portfolio (within rounding).
    assert sum(pcts) == pytest.approx(100.0, abs=0.5)

    # Each sector's value equals the deterministic sum of its positions' values
    # — i.e. the figure is grounded, not model-derived.
    positions = s["positions"]
    for row in sc:
        expected = sum(
            p["current_value_rc"] for p in positions if p["sector"] == row["sector"]
        )
        assert row["current_value_rc"] == pytest.approx(round(expected, 2), abs=0.01)
        # Grounded display strings, no currency symbol.
        assert row["pct_display"].endswith("%")
        assert "$" not in row["current_value_display"]


def test_sector_concentration_empty_when_no_live_value():
    # Zero-holdings investor has no exposure → empty concentration, not a crash.
    s = dal.get_portfolio_summary("INV022")  # Henrik Sorensen
    assert s["sector_concentration"] == []
