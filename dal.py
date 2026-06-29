"""
Data Access Layer (DAL) for EquiTie Investor Assistant.

All financial calculations are deterministic Pandas operations.
The LLM never touches raw data — it calls these functions via tool wrappers.

Key design decisions:
- All monetary outputs are returned in the investor's reporting_currency.
- FX conversion always routes through USD (currency → USD → target).
- Current value uses the latest valuation mark per deal.
- Tallybook partial secondary: realised fraction offsets remaining live units.
- Yappio write-off / Helianthe exit: current value = 0, MOIC includes distributions.
- Multi-round companies (Forgecraft, Qubrium, etc.) are grouped by company_id.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

import pandas as pd
import streamlit as st

from config import (
    ALLOC_ACTIVE,
    ALLOC_PENDING,
    COMPANY_EXITED,
    COMPANY_WRITTEN_OFF,
    DATA_DIR,
    FEE_TYPE_ADMIN,
    FEE_TYPE_MGMT,
    FEE_TYPE_STRUCTURING,
    REPORT_DATE,
    STATUS_OVERDUE,
    STATUS_PAID,
    STATUS_UPCOMING,
)

# ---------------------------------------------------------------------------
# Raw loaders — cached so Streamlit never re-reads from disk on re-runs
# ---------------------------------------------------------------------------


@st.cache_data
def load_investors() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "investors.csv"))
    df["age"] = pd.to_numeric(df["age"], errors="coerce")
    return df


@st.cache_data
def load_portfolio_companies() -> pd.DataFrame:
    return pd.read_csv(os.path.join(DATA_DIR, "portfolio_companies.csv"))


@st.cache_data
def load_deals() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "deals.csv"))
    df["deal_date"] = pd.to_datetime(df["deal_date"])
    return df


@st.cache_data
def load_allocations() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "allocations.csv"))
    df["allocation_date"] = pd.to_datetime(df["allocation_date"])
    return df


@st.cache_data
def load_valuations() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "valuations.csv"))
    df["valuation_date"] = pd.to_datetime(df["valuation_date"])
    return df


@st.cache_data
def load_capital_calls() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "capital_calls.csv"))
    df["due_date"] = pd.to_datetime(df["due_date"])
    df["call_date"] = pd.to_datetime(df["call_date"])
    return df


@st.cache_data
def load_fees() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "fees.csv"))
    df["due_date"] = pd.to_datetime(df["due_date"])
    return df


@st.cache_data
def load_distributions() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "distributions.csv"))
    df["distribution_date"] = pd.to_datetime(df["distribution_date"])
    return df


@st.cache_data
def load_statement_lines() -> pd.DataFrame:
    df = pd.read_csv(os.path.join(DATA_DIR, "statement_lines.csv"))
    df["date"] = pd.to_datetime(df["date"])
    return df


@st.cache_data
def load_fx_rates() -> pd.DataFrame:
    return pd.read_csv(os.path.join(DATA_DIR, "fx_rates.csv"))


# ---------------------------------------------------------------------------
# FX helpers
# ---------------------------------------------------------------------------


@st.cache_data
def _build_fx_map() -> dict[str, float]:
    """Return {currency: to_usd} mapping."""
    fx = load_fx_rates()
    return dict(zip(fx["currency"], fx["to_usd"]))


def to_usd(amount: float, currency: str) -> float:
    """Convert *amount* in *currency* to USD."""
    fx = _build_fx_map()
    rate = fx.get(currency, 1.0)
    return amount * rate


def from_usd(amount_usd: float, target_currency: str) -> float:
    """Convert USD *amount_usd* into *target_currency*."""
    fx = _build_fx_map()
    rate = fx.get(target_currency, 1.0)
    # 1 target_currency = rate USD  ⟹  1 USD = 1/rate target_currency
    return amount_usd / rate if rate else 0.0


def convert(amount: float, src_currency: str, tgt_currency: str) -> float:
    """Convert *amount* from *src_currency* to *tgt_currency* via USD."""
    if src_currency == tgt_currency:
        return amount
    return from_usd(to_usd(amount, src_currency), tgt_currency)


# ---------------------------------------------------------------------------
# Display formatting
# ---------------------------------------------------------------------------
# Every figure the LLM is allowed to quote is also returned as a pre-formatted
# string (e.g. "USD 462,500.00", "18.50x"). The model is instructed to copy
# these *_display strings verbatim and never to compute a number itself — this
# closes the failure mode where the model multiplied a correct MOIC by a
# fabricated cost basis to invent a current value.
#
# Currency is rendered with an ISO code prefix ("USD 1,234.00"), never a "$"
# sign, so Streamlit's markdown cannot mis-parse it as LaTeX math.


def _fmt_money(amount: Any, currency: str) -> str | None:
    """Format *amount* as 'CCY 1,234.00'. Returns None for missing values."""
    if amount is None or pd.isna(amount):
        return None
    return f"{currency} {amount:,.2f}"


def _fmt_price(amount: Any, currency: str) -> str | None:
    """Format a per-unit share price with 4dp precision."""
    if amount is None or pd.isna(amount):
        return None
    return f"{currency} {amount:,.4f}"


def _fmt_multiple(value: Any) -> str | None:
    """Format a multiple as '2.94x'. Returns None for missing values."""
    if value is None or pd.isna(value):
        return None
    return f"{value:.2f}x"


def _fmt_pct(value: Any) -> str | None:
    """Format a percentage as '2.00%'. Returns None for missing values."""
    if value is None or pd.isna(value):
        return None
    return f"{value:.2f}%"


def _attach_position_displays(pos: dict[str, Any], rc: str) -> dict[str, Any]:
    """Add quote-verbatim *_display strings to a per-allocation position dict."""
    deal_ccy = pos.get("deal_currency", rc)
    pos["commitment_display"] = _fmt_money(pos.get("commitment_rc"), rc)
    pos["contributed_display"] = _fmt_money(pos.get("contributed_rc"), rc)
    pos["outstanding_display"] = _fmt_money(pos.get("outstanding_commitment_rc"), rc)
    pos["current_value_display"] = _fmt_money(pos.get("current_value_rc"), rc)
    pos["realised_net_display"] = _fmt_money(pos.get("realised_net_rc"), rc)
    pos["moic_display"] = _fmt_multiple(pos.get("moic"))
    pos["dpi_display"] = _fmt_multiple(pos.get("dpi"))
    pos["rvpi_display"] = _fmt_multiple(pos.get("rvpi"))
    # Original deal-currency context (the brief asks us to show this too)
    pos["contributed_deal_ccy_display"] = _fmt_money(pos.get("contributed_amount"), deal_ccy)
    pos["current_value_deal_ccy_display"] = _fmt_money(pos.get("current_value_deal_ccy"), deal_ccy)
    pos["share_price_display"] = _fmt_price(pos.get("share_price"), deal_ccy)
    pos["effective_share_price_display"] = _fmt_price(pos.get("effective_share_price"), deal_ccy)
    return pos


def _attach_company_displays(comp: dict[str, Any], rc: str) -> dict[str, Any]:
    """Add quote-verbatim *_display strings to a per-company aggregate dict."""
    comp["total_committed_display"] = _fmt_money(comp.get("total_committed_rc"), rc)
    comp["total_contributed_display"] = _fmt_money(comp.get("total_contributed_rc"), rc)
    comp["total_outstanding_display"] = _fmt_money(comp.get("total_outstanding_rc"), rc)
    comp["total_current_value_display"] = _fmt_money(comp.get("total_current_value_rc"), rc)
    comp["total_realised_net_display"] = _fmt_money(comp.get("total_realised_net_rc"), rc)
    comp["company_moic_display"] = _fmt_multiple(comp.get("company_moic"))
    return comp


# ---------------------------------------------------------------------------
# Derived helpers
# ---------------------------------------------------------------------------


@st.cache_data
def _latest_valuations() -> pd.DataFrame:
    """One row per deal_id: the most recent valuation mark."""
    val = load_valuations()
    idx = val.groupby("deal_id")["valuation_date"].idxmax()
    return val.loc[idx].set_index("deal_id")


def _get_investor(investor_id: str) -> pd.Series:
    investors = load_investors()
    row = investors[investors["investor_id"] == investor_id]
    if row.empty:
        raise ValueError(f"Investor {investor_id!r} not found.")
    return row.iloc[0]


def _reporting_currency(investor_id: str) -> str:
    return _get_investor(investor_id)["reporting_currency"]


# ---------------------------------------------------------------------------
# Core portfolio computation
# ---------------------------------------------------------------------------


def _build_allocation_positions(investor_id: str) -> pd.DataFrame:
    """
    Return one row per allocation for *investor_id*, enriched with:
    - latest share price and valuation mark source
    - current_value_deal_ccy  (unrealised, after realised-fraction offset)
    - realised_net_deal_ccy   (net distributions received)
    - contributed_usd, current_value_usd, realised_net_usd
    - moic (total), dpi, rvpi
    - company metadata (name, sector, status, round)
    """
    allocs = load_allocations()
    inv_allocs = allocs[allocs["investor_id"] == investor_id].copy()

    if inv_allocs.empty:
        return pd.DataFrame()

    deals = load_deals()
    companies = load_portfolio_companies()
    latest_val = _latest_valuations()
    distributions = load_distributions()
    inv_dists = distributions[distributions["investor_id"] == investor_id].copy()

    # Join deal metadata — exclude deal_currency (already in allocations)
    deal_cols = [
        "deal_id", "company_id", "company_name", "round", "instrument",
        "deal_date", "entry_share_price",
        "std_mgmt_fee_pct", "std_performance_fee_pct",
        "std_structuring_fee_pct", "std_admin_fee_usd", "status",
    ]
    inv_allocs = inv_allocs.merge(deals[deal_cols], on="deal_id", how="left")

    # Join company metadata (sector, hq_country)
    inv_allocs = inv_allocs.merge(
        companies[["company_id", "sector", "hq_country", "status"]],
        on="company_id",
        how="left",
        suffixes=("", "_company"),
    )

    # Join latest valuation
    inv_allocs = inv_allocs.join(
        latest_val[["share_price", "mark_source", "multiple_vs_entry", "valuation_date"]],
        on="deal_id",
        how="left",
    )

    # Sum distributions per allocation
    if not inv_dists.empty:
        dist_summary = inv_dists.groupby("allocation_id").agg(
            total_gross=("gross_amount", "sum"),
            total_perf_fee=("performance_fee_amount", "sum"),
            total_net=("net_amount", "sum"),
            realised_fraction=("fraction_of_units", "sum"),
        ).reset_index()
    else:
        dist_summary = pd.DataFrame(columns=[
            "allocation_id", "total_gross", "total_perf_fee",
            "total_net", "realised_fraction",
        ])

    inv_allocs = inv_allocs.merge(dist_summary, on="allocation_id", how="left")
    inv_allocs["realised_fraction"] = inv_allocs["realised_fraction"].fillna(0.0)
    inv_allocs["total_net"] = inv_allocs["total_net"].fillna(0.0)
    inv_allocs["total_gross"] = inv_allocs["total_gross"].fillna(0.0)
    inv_allocs["total_perf_fee"] = inv_allocs["total_perf_fee"].fillna(0.0)

    # ----------------------------------------------------------------
    # Current value calculation (deal currency, pre-FX)
    # Rules:
    #   1. Exited / Written Off → current value = 0 (proceeds already in dists)
    #   2. Pending allocation → current value = 0 (no capital deployed)
    #   3. Active: units × (1 − realised_fraction) × latest share_price
    # ----------------------------------------------------------------
    def _current_value(row: pd.Series) -> float:
        company_status = row.get("status_company") or row.get("status", COMPANY_EXITED)
        # Normalise — company status may come from status_company col
        if company_status in (COMPANY_EXITED, COMPANY_WRITTEN_OFF):
            return 0.0
        if row["allocation_status"] == ALLOC_PENDING:
            return 0.0
        live_fraction = 1.0 - row["realised_fraction"]
        return row["units"] * live_fraction * row["share_price"]

    inv_allocs["current_value_deal_ccy"] = inv_allocs.apply(_current_value, axis=1)

    # Realised net is already in deal_currency (distributions.currency == deal_currency)
    inv_allocs["realised_net_deal_ccy"] = inv_allocs["total_net"]

    # ----------------------------------------------------------------
    # FX: convert to USD, then to reporting currency
    # ----------------------------------------------------------------
    rc = _reporting_currency(investor_id)

    def _to_rc(amount: float, ccy: str) -> float:
        return convert(amount, ccy, rc)

    inv_allocs["contributed_rc"] = inv_allocs.apply(
        lambda r: _to_rc(r["contributed_amount"], r["deal_currency"]), axis=1
    )
    inv_allocs["commitment_rc"] = inv_allocs.apply(
        lambda r: _to_rc(r["commitment_amount"], r["deal_currency"]), axis=1
    )
    inv_allocs["outstanding_commitment_rc"] = inv_allocs.apply(
        lambda r: _to_rc(r["outstanding_commitment"], r["deal_currency"]), axis=1
    )
    inv_allocs["current_value_rc"] = inv_allocs.apply(
        lambda r: _to_rc(r["current_value_deal_ccy"], r["deal_currency"]), axis=1
    )
    inv_allocs["realised_net_rc"] = inv_allocs.apply(
        lambda r: _to_rc(r["realised_net_deal_ccy"], r["deal_currency"]), axis=1
    )

    # ----------------------------------------------------------------
    # MOIC / DPI / RVPI — only meaningful when capital has been contributed
    # ----------------------------------------------------------------
    def _moic(row: pd.Series) -> float | None:
        if row["contributed_rc"] <= 0:
            return None
        return (row["current_value_rc"] + row["realised_net_rc"]) / row["contributed_rc"]

    def _dpi(row: pd.Series) -> float | None:
        if row["contributed_rc"] <= 0:
            return None
        return row["realised_net_rc"] / row["contributed_rc"]

    def _rvpi(row: pd.Series) -> float | None:
        if row["contributed_rc"] <= 0:
            return None
        return row["current_value_rc"] / row["contributed_rc"]

    inv_allocs["moic"] = inv_allocs.apply(_moic, axis=1)
    inv_allocs["dpi"] = inv_allocs.apply(_dpi, axis=1)
    inv_allocs["rvpi"] = inv_allocs.apply(_rvpi, axis=1)
    inv_allocs["reporting_currency"] = rc

    return inv_allocs


# ---------------------------------------------------------------------------
# Public API functions
# ---------------------------------------------------------------------------


def get_investor_profile(investor_id: str) -> dict[str, Any]:
    """Return investor profile plus derived signals (deal count, top sectors)."""
    inv = _get_investor(investor_id)
    allocs = load_allocations()
    inv_allocs = allocs[allocs["investor_id"] == investor_id]

    deal_count = len(inv_allocs)

    # Derive top sectors
    if not inv_allocs.empty:
        deals = load_deals()
        companies = load_portfolio_companies()
        enriched = inv_allocs.merge(deals[["deal_id", "company_id"]], on="deal_id", how="left")
        enriched = enriched.merge(
            companies[["company_id", "sector"]], on="company_id", how="left"
        )
        top_sectors = (
            enriched["sector"].dropna().value_counts().head(3).index.tolist()
        )
    else:
        top_sectors = []

    return {
        "investor_id": inv["investor_id"],
        "investor_name": inv["investor_name"],
        "investor_type": inv["investor_type"],
        "country": inv["country"],
        "reporting_currency": inv["reporting_currency"],
        "age": inv["age"],
        "tech_savviness": inv["tech_savviness"],
        "kyc_status": inv["kyc_status"],
        "onboarded_date": inv["onboarded_date"],
        "deal_count": deal_count,
        "top_sectors": top_sectors,
    }


def get_portfolio_summary(investor_id: str) -> dict[str, Any]:
    """
    Return a high-level portfolio summary for *investor_id*.

    Returns a dict containing:
    - total_committed_rc, total_contributed_rc, total_outstanding_rc
    - total_current_value_rc, total_realised_net_rc
    - portfolio_moic, portfolio_dpi, portfolio_rvpi
    - reporting_currency
    - positions: list of per-allocation dicts
    - company_positions: list aggregated by company_id (cross-round)
    - zero_holdings: bool (True for Henrik / Lara edge case)
    """
    rc = _reporting_currency(investor_id)
    positions_df = _build_allocation_positions(investor_id)

    if positions_df.empty:
        return {
            "zero_holdings": True,
            "reporting_currency": rc,
            "total_committed_rc": 0.0,
            "total_contributed_rc": 0.0,
            "total_outstanding_rc": 0.0,
            "total_current_value_rc": 0.0,
            "total_realised_net_rc": 0.0,
            "portfolio_moic": None,
            "portfolio_dpi": None,
            "portfolio_rvpi": None,
            "positions": [],
            "company_positions": [],
            "sector_concentration": [],
        }

    total_committed = positions_df["commitment_rc"].sum()
    total_contributed = positions_df["contributed_rc"].sum()
    total_outstanding = positions_df["outstanding_commitment_rc"].sum()
    total_current_value = positions_df["current_value_rc"].sum()
    total_realised = positions_df["realised_net_rc"].sum()

    # Portfolio-level MOIC: weight by contributed capital
    if total_contributed > 0:
        portfolio_moic = (total_current_value + total_realised) / total_contributed
        portfolio_dpi = total_realised / total_contributed
        portfolio_rvpi = total_current_value / total_contributed
    else:
        portfolio_moic = portfolio_dpi = portfolio_rvpi = None

    # Per-allocation positions for granular view
    position_cols = [
        "allocation_id", "deal_id", "company_id", "company_name",
        "round", "sector", "hq_country", "deal_currency", "reporting_currency",
        "allocation_status", "allocation_date", "fee_discount",
        "commitment_amount", "commitment_rc",
        "contributed_amount", "contributed_rc",
        "outstanding_commitment", "outstanding_commitment_rc",
        "effective_share_price", "units", "realised_fraction",
        "share_price", "mark_source", "valuation_date", "multiple_vs_entry",
        "current_value_deal_ccy", "current_value_rc",
        "realised_net_deal_ccy", "realised_net_rc",
        "moic", "dpi", "rvpi",
        "mgmt_fee_pct", "performance_fee_pct",
        "structuring_fee_pct", "admin_fee_usd",
        "std_mgmt_fee_pct", "std_performance_fee_pct",
        "std_structuring_fee_pct", "std_admin_fee_usd",
        "status",
    ]
    available_cols = [c for c in position_cols if c in positions_df.columns]
    positions_list = positions_df[available_cols].to_dict(orient="records")
    positions_list = [_attach_position_displays(p, rc) for p in positions_list]

    # Cross-round company aggregation (the "Forgecraft" trap)
    company_agg = (
        positions_df.groupby("company_id")
        .agg(
            company_name=("company_name", "first"),
            sector=("sector", "first"),
            rounds=("round", lambda x: ", ".join(sorted(x.unique()))),
            num_deals=("deal_id", "nunique"),
            total_committed_rc=("commitment_rc", "sum"),
            total_contributed_rc=("contributed_rc", "sum"),
            total_outstanding_rc=("outstanding_commitment_rc", "sum"),
            total_current_value_rc=("current_value_rc", "sum"),
            total_realised_net_rc=("realised_net_rc", "sum"),
            company_status=("status", "first"),
        )
        .reset_index()
    )
    company_agg["company_moic"] = company_agg.apply(
        lambda r: (r["total_current_value_rc"] + r["total_realised_net_rc"]) / r["total_contributed_rc"]
        if r["total_contributed_rc"] > 0 else None,
        axis=1,
    )
    company_agg["reporting_currency"] = rc
    company_positions = company_agg.to_dict(orient="records")
    company_positions = [_attach_company_displays(c, rc) for c in company_positions]

    # ----------------------------------------------------------------
    # Sector concentration by current value (exposure), sorted descending.
    # This is the grounded answer to "what's my biggest concentration?" — the
    # model must read these figures, never sum positions itself. Note this is
    # a VALUE-weighted view; the profile's top_sectors is a COUNT-weighted view.
    # Denominator is total current (unrealised) value; sectors with no live
    # exposure are omitted. Realised proceeds are cash, not exposure, so they
    # are excluded here by design.
    # ----------------------------------------------------------------
    sector_concentration: list[dict] = []
    if total_current_value > 0:
        sector_val = (
            positions_df.groupby("sector")["current_value_rc"].sum()
        )
        sector_val = sector_val[sector_val > 0].sort_values(ascending=False)
        for sector, val in sector_val.items():
            pct = val / total_current_value * 100
            sector_concentration.append({
                "sector": sector,
                "current_value_rc": round(val, 2),
                "pct_of_value": round(pct, 2),
                "current_value_display": _fmt_money(val, rc),
                "pct_display": _fmt_pct(pct),
            })

    return {
        "zero_holdings": False,
        "reporting_currency": rc,
        "total_committed_rc": round(total_committed, 2),
        "total_contributed_rc": round(total_contributed, 2),
        "total_outstanding_rc": round(total_outstanding, 2),
        "total_current_value_rc": round(total_current_value, 2),
        "total_realised_net_rc": round(total_realised, 2),
        "portfolio_moic": round(portfolio_moic, 4) if portfolio_moic is not None else None,
        "portfolio_dpi": round(portfolio_dpi, 4) if portfolio_dpi is not None else None,
        "portfolio_rvpi": round(portfolio_rvpi, 4) if portfolio_rvpi is not None else None,
        # Quote-verbatim display strings (the model must copy these, not recompute)
        "total_committed_display": _fmt_money(total_committed, rc),
        "total_contributed_display": _fmt_money(total_contributed, rc),
        "total_outstanding_display": _fmt_money(total_outstanding, rc),
        "total_current_value_display": _fmt_money(total_current_value, rc),
        "total_realised_net_display": _fmt_money(total_realised, rc),
        "portfolio_moic_display": _fmt_multiple(portfolio_moic),
        "portfolio_dpi_display": _fmt_multiple(portfolio_dpi),
        "portfolio_rvpi_display": _fmt_multiple(portfolio_rvpi),
        "positions": positions_list,
        "company_positions": company_positions,
        "sector_concentration": sector_concentration,
    }


def get_upcoming_obligations(investor_id: str) -> dict[str, Any]:
    """
    Return all outstanding financial obligations for *investor_id*:
    - Upcoming / Overdue capital calls (status != Paid)
    - Upcoming / Overdue fees (Management, Admin — excludes already-Paid)
    All amounts converted to the investor's reporting currency.
    """
    rc = _reporting_currency(investor_id)
    report_dt = pd.Timestamp(REPORT_DATE)

    # --- Capital calls ---
    calls = load_capital_calls()
    inv_calls = calls[
        (calls["investor_id"] == investor_id)
        & (calls["status"].isin([STATUS_UPCOMING, STATUS_OVERDUE]))
    ].copy()

    call_list: list[dict] = []
    for _, row in inv_calls.iterrows():
        amount_rc = convert(row["amount"], row["currency"], rc)
        days_until = (row["due_date"] - report_dt).days
        call_list.append({
            "type": "Capital Call",
            "call_id": row["call_id"],
            "deal_id": row["deal_id"],
            "call_number": int(row["call_number"]),
            "due_date": str(row["due_date"].date()),
            "days_until_due": days_until,
            "amount_deal_ccy": round(row["amount"], 2),
            "deal_currency": row["currency"],
            "amount_rc": round(amount_rc, 2),
            "amount_display": _fmt_money(amount_rc, rc),
            "amount_deal_ccy_display": _fmt_money(row["amount"], row["currency"]),
            "reporting_currency": rc,
            "status": row["status"],
        })

    # --- Fees (upcoming / overdue) ---
    # Per the Dataset Guide, upcoming obligations are capital calls plus
    # Management and Admin fees only. Structuring fees are one-time charges
    # levied historically at deal close and are not a forward obligation, so
    # they are excluded here even if a stray row were ever non-Paid.
    fees = load_fees()
    inv_fees = fees[
        (fees["investor_id"] == investor_id)
        & (fees["fee_type"].isin([FEE_TYPE_MGMT, FEE_TYPE_ADMIN]))
        & (fees["status"].isin([STATUS_UPCOMING, STATUS_OVERDUE]))
    ].copy()

    fee_list: list[dict] = []
    for _, row in inv_fees.iterrows():
        # Admin fees are always billed in USD; others in deal currency
        fee_ccy = row["currency"]
        amount_rc = convert(row["amount"], fee_ccy, rc)
        days_until = (row["due_date"] - report_dt).days
        fee_list.append({
            "type": row["fee_type"],
            "fee_id": row["fee_id"],
            "deal_id": row["deal_id"],
            "period": row["period"],
            "due_date": str(row["due_date"].date()),
            "days_until_due": days_until,
            "amount_deal_ccy": round(row["amount"], 2),
            "deal_currency": fee_ccy,
            "amount_rc": round(amount_rc, 2),
            "amount_display": _fmt_money(amount_rc, rc),
            "amount_deal_ccy_display": _fmt_money(row["amount"], fee_ccy),
            "reporting_currency": rc,
            "status": row["status"],
        })

    total_obligations_rc = (
        sum(c["amount_rc"] for c in call_list)
        + sum(f["amount_rc"] for f in fee_list)
    )

    return {
        "reporting_currency": rc,
        "total_obligations_rc": round(total_obligations_rc, 2),
        "total_obligations_display": _fmt_money(total_obligations_rc, rc),
        "capital_calls": sorted(call_list, key=lambda x: x["due_date"]),
        "fees": sorted(fee_list, key=lambda x: x["due_date"]),
    }


def get_transaction_history(investor_id: str) -> dict[str, Any]:
    """
    Return the investor's full account statement (statement_lines), enriched
    with company names and converted to the reporting currency.
    Lines are sorted descending by date (most recent first).
    Negative amounts = cash out (contributions, fees).
    Positive amounts = cash in (distributions).
    """
    rc = _reporting_currency(investor_id)
    lines = load_statement_lines()
    deals = load_deals()

    inv_lines = lines[lines["investor_id"] == investor_id].copy()

    if inv_lines.empty:
        return {
            "reporting_currency": rc,
            "total_contributed": 0.0,
            "total_fees_paid": 0.0,
            "total_distributions_received": 0.0,
            "net_cashflow_rc": 0.0,
            "transactions": [],
        }

    # Join company name + round onto each statement line for display.
    inv_lines = inv_lines.merge(
        deals[["deal_id", "company_name", "round"]], on="deal_id", how="left"
    )

    inv_lines["amount_rc"] = inv_lines.apply(
        lambda r: convert(r["amount"], r["currency"], rc), axis=1
    )

    # Aggregate totals
    contrib_mask = inv_lines["type"] == "Capital Contribution"
    fee_mask = inv_lines["type"].isin(
        [FEE_TYPE_MGMT, FEE_TYPE_STRUCTURING, FEE_TYPE_ADMIN]
    )
    dist_mask = inv_lines["type"].isin(["Exit Proceeds", "Secondary Sale"])

    total_contributed = abs(inv_lines.loc[contrib_mask, "amount_rc"].sum())
    total_fees = abs(inv_lines.loc[fee_mask, "amount_rc"].sum())
    total_distributions = inv_lines.loc[dist_mask, "amount_rc"].sum()
    net_cashflow = inv_lines["amount_rc"].sum()

    txn_records = (
        inv_lines.sort_values("date", ascending=False)
        [[
            "line_id", "date", "type", "deal_id", "company_name",
            "round", "amount", "currency", "amount_rc", "reference_id",
        ]]
        .assign(
            date=lambda df: df["date"].dt.strftime("%Y-%m-%d"),
            reporting_currency=rc,
        )
        .to_dict(orient="records")
    )
    for t in txn_records:
        t["amount_display"] = _fmt_money(t.get("amount_rc"), rc)
        t["amount_deal_ccy_display"] = _fmt_money(t.get("amount"), t.get("currency", rc))

    return {
        "reporting_currency": rc,
        "total_contributed_rc": round(total_contributed, 2),
        "total_fees_paid_rc": round(total_fees, 2),
        "total_distributions_received_rc": round(total_distributions, 2),
        "net_cashflow_rc": round(net_cashflow, 2),
        "total_contributed_display": _fmt_money(total_contributed, rc),
        "total_fees_paid_display": _fmt_money(total_fees, rc),
        "total_distributions_received_display": _fmt_money(total_distributions, rc),
        "net_cashflow_display": _fmt_money(net_cashflow, rc),
        "transactions": txn_records,
    }


def get_fee_breakdown(investor_id: str) -> dict[str, Any]:
    """
    Return per-deal fee breakdown comparing effective rates vs deal standards.
    Highlights where the investor has negotiated a discount.
    """
    rc = _reporting_currency(investor_id)
    allocs = load_allocations()
    deals = load_deals()
    fees = load_fees()

    inv_allocs = allocs[allocs["investor_id"] == investor_id].copy()
    if inv_allocs.empty:
        return {"reporting_currency": rc, "fee_summary": []}

    inv_allocs = inv_allocs.merge(
        deals[["deal_id", "company_name", "round", "deal_currency",
               "std_mgmt_fee_pct", "std_performance_fee_pct",
               "std_structuring_fee_pct", "std_admin_fee_usd"]],
        on="deal_id", how="left",
    )

    # Paid fees per allocation
    inv_fees = fees[fees["investor_id"] == investor_id].copy()
    paid_by_alloc = (
        inv_fees[inv_fees["status"] == STATUS_PAID]
        .groupby(["allocation_id", "fee_type"])["amount"]
        .sum()
        .unstack(fill_value=0)
        .reset_index()
    )

    inv_allocs = inv_allocs.merge(paid_by_alloc, on="allocation_id", how="left")

    summary = []
    for _, row in inv_allocs.iterrows():
        ccy = row["deal_currency_x"] if "deal_currency_x" in row.index else row["deal_currency"]
        summary.append({
            "deal_id": row["deal_id"],
            "company_name": row["company_name_x"] if "company_name_x" in row.index else row.get("company_name"),
            "round": row["round"],
            "fee_discount": row["fee_discount"],
            "effective_mgmt_fee_pct": row["mgmt_fee_pct"],
            "std_mgmt_fee_pct": row["std_mgmt_fee_pct"],
            "effective_performance_fee_pct": row["performance_fee_pct"],
            "std_performance_fee_pct": row["std_performance_fee_pct"],
            "effective_structuring_fee_pct": row["structuring_fee_pct"],
            "std_structuring_fee_pct": row["std_structuring_fee_pct"],
            "effective_admin_fee_usd": row["admin_fee_usd"],
            "std_admin_fee_usd": row["std_admin_fee_usd"],
            "deal_currency": ccy,
            "reporting_currency": rc,
            # Quote-verbatim display strings (copy these, never recompute)
            "effective_mgmt_fee_display": _fmt_pct(row["mgmt_fee_pct"]),
            "std_mgmt_fee_display": _fmt_pct(row["std_mgmt_fee_pct"]),
            "effective_performance_fee_display": _fmt_pct(row["performance_fee_pct"]),
            "std_performance_fee_display": _fmt_pct(row["std_performance_fee_pct"]),
            "effective_structuring_fee_display": _fmt_pct(row["structuring_fee_pct"]),
            "std_structuring_fee_display": _fmt_pct(row["std_structuring_fee_pct"]),
            "effective_admin_fee_display": _fmt_money(row["admin_fee_usd"], "USD"),
            "std_admin_fee_display": _fmt_money(row["std_admin_fee_usd"], "USD"),
        })

    return {"reporting_currency": rc, "fee_summary": summary}


def get_deal_deep_dive(investor_id: str, deal_id: str) -> dict[str, Any]:
    """
    Return granular detail for a specific deal allocation of *investor_id*.
    Includes full valuation history, all capital calls, all fees, all distributions.
    """
    rc = _reporting_currency(investor_id)
    allocs = load_allocations()
    alloc = allocs[
        (allocs["investor_id"] == investor_id) & (allocs["deal_id"] == deal_id)
    ]
    if alloc.empty:
        return {"error": f"No allocation found for investor {investor_id} in deal {deal_id}."}

    alloc_row = alloc.iloc[0]
    alloc_id = alloc_row["allocation_id"]
    deal_ccy = alloc_row["deal_currency"]

    # Valuation history
    val = load_valuations()
    val_history = (
        val[val["deal_id"] == deal_id]
        .sort_values("valuation_date")
        [["valuation_date", "share_price", "company_valuation_m", "mark_source", "multiple_vs_entry"]]
        .assign(valuation_date=lambda df: df["valuation_date"].dt.strftime("%Y-%m-%d"))
        .to_dict(orient="records")
    )

    # Capital calls
    calls = load_capital_calls()
    call_rows = (
        calls[calls["allocation_id"] == alloc_id]
        .sort_values("call_date")
        [["call_id", "call_number", "call_date", "due_date", "amount", "currency", "status"]]
        .assign(
            call_date=lambda df: df["call_date"].dt.strftime("%Y-%m-%d"),
            due_date=lambda df: df["due_date"].dt.strftime("%Y-%m-%d"),
        )
        .to_dict(orient="records")
    )

    # Fees
    fees = load_fees()
    fee_rows = (
        fees[fees["allocation_id"] == alloc_id]
        .sort_values("due_date")
        [["fee_id", "fee_type", "period", "fee_rate_pct", "basis",
          "amount", "currency", "due_date", "status"]]
        .assign(due_date=lambda df: df["due_date"].dt.strftime("%Y-%m-%d"))
        .to_dict(orient="records")
    )

    # Distributions
    dists = load_distributions()
    dist_rows = (
        dists[dists["allocation_id"] == alloc_id]
        .sort_values("distribution_date")
        [["distribution_id", "distribution_date", "distribution_type",
          "gross_amount", "performance_fee_pct", "performance_fee_amount",
          "net_amount", "currency", "fraction_of_units"]]
        .assign(distribution_date=lambda df: df["distribution_date"].dt.strftime("%Y-%m-%d"))
        .to_dict(orient="records")
    )

    # Current value calculation for this allocation
    positions = _build_allocation_positions(investor_id)
    pos = positions[positions["allocation_id"] == alloc_id]
    if not pos.empty:
        p = pos.iloc[0]
        current_value_rc = p["current_value_rc"]
        moic = p["moic"]
        dpi = p["dpi"]
        rvpi = p["rvpi"]
        realised_net_rc = p["realised_net_rc"]
    else:
        current_value_rc = moic = dpi = rvpi = realised_net_rc = None

    return {
        "allocation_id": alloc_id,
        "deal_id": deal_id,
        "deal_currency": deal_ccy,
        "reporting_currency": rc,
        "commitment_amount": alloc_row["commitment_amount"],
        "contributed_amount": alloc_row["contributed_amount"],
        "outstanding_commitment": alloc_row["outstanding_commitment"],
        "effective_share_price": alloc_row["effective_share_price"],
        "price_discount_pct": alloc_row["price_discount_pct"],
        "units": alloc_row["units"],
        "allocation_status": alloc_row["allocation_status"],
        "current_value_rc": round(current_value_rc, 2) if current_value_rc is not None else None,
        "realised_net_rc": round(realised_net_rc, 2) if realised_net_rc is not None else None,
        "moic": round(moic, 4) if moic is not None else None,
        "dpi": round(dpi, 4) if dpi is not None else None,
        "rvpi": round(rvpi, 4) if rvpi is not None else None,
        # Quote-verbatim display strings (copy these, never recompute)
        "commitment_display": _fmt_money(alloc_row["commitment_amount"], deal_ccy),
        "contributed_display": _fmt_money(alloc_row["contributed_amount"], deal_ccy),
        "outstanding_display": _fmt_money(alloc_row["outstanding_commitment"], deal_ccy),
        "effective_share_price_display": _fmt_price(alloc_row["effective_share_price"], deal_ccy),
        "price_discount_display": _fmt_pct(alloc_row["price_discount_pct"]),
        "current_value_display": _fmt_money(current_value_rc, rc),
        "realised_net_display": _fmt_money(realised_net_rc, rc),
        "moic_display": _fmt_multiple(moic),
        "dpi_display": _fmt_multiple(dpi),
        "rvpi_display": _fmt_multiple(rvpi),
        "valuation_history": val_history,
        "capital_calls": call_rows,
        "fees": fee_rows,
        "distributions": dist_rows,
    }
