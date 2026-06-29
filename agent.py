"""
LLM Orchestration layer for the EquiTie Investor Assistant.

Uses the google-genai SDK with native Function Calling.
The conversation loop:
  1. Build a dynamic, personalised system prompt for the active investor.
  2. Send the full conversation history + any new user message to Gemini.
  3. If Gemini returns a function_call, dispatch it to InvestorToolSet.dispatch()
     and feed the result back as a function_response — repeat until Gemini
     returns a final text response.
  4. Return the final assistant message.

System prompt personalisation:
  - High tech_savviness → dense markdown tables, no PE jargon explanations.
  - Low / Medium → warm prose, inline definitions of MOIC / DPI / carry etc.
  - Always anchors to REPORT_DATE so the model cannot hallucinate "today".
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

import google.genai as genai
from google.genai import types

import dal
from config import (
    MODEL_NAME,
    REPORT_DATE,
    SAVVINESS_HIGH,
    SAVVINESS_LOW,
    SAVVINESS_MEDIUM,
    SOURCE_FOOTER_MARKER,
    SOURCE_FOOTER_MAX_PER_CATEGORY,
)
from tools import InvestorToolSet


# ---------------------------------------------------------------------------
# Client initialisation (module-level singleton — shared across Streamlit reruns)
# ---------------------------------------------------------------------------

def _init_client() -> genai.Client:
    """Initialise and return a Gemini client using GOOGLE_API_KEY env var."""
    api_key = os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise EnvironmentError(
            "GOOGLE_API_KEY environment variable is not set. "
            "Add it to your shell or a .env file."
        )
    return genai.Client(api_key=api_key)


# ---------------------------------------------------------------------------
# System prompt builder
# ---------------------------------------------------------------------------

def _build_system_prompt(investor_id: str) -> str:
    """
    Construct a personalised system prompt for *investor_id*.

    Personalisation axes:
    - tech_savviness (High vs Low/Medium) controls verbosity and jargon.
    - deal_count personalises the opening framing.
    - Report date is hard-coded so the model cannot drift.
    """
    profile = dal.get_investor_profile(investor_id)
    savviness = profile.get("tech_savviness", SAVVINESS_MEDIUM)
    deal_count = profile.get("deal_count", 0)
    name = profile.get("investor_name", "Investor")
    rc = profile.get("reporting_currency", "USD")

    # Age may be blank/NaN for Entity investors — guard before using it.
    age = profile.get("age")
    age_known = age is not None and not (isinstance(age, float) and math.isnan(age))
    age_str = str(int(age)) if age_known else "Not provided (entity)"

    # Derived personalisation signal: the investor's most-active sectors.
    top_sectors = profile.get("top_sectors") or []

    # ----- Tone block (driven by tech_savviness) -----
    if savviness == SAVVINESS_HIGH:
        tone_block = (
            "RESPONSE STYLE — HIGH SAVVINESS:\n"
            "- The investor is financially sophisticated. Be terse and precise.\n"
            "- Lead with numbers. Use compact markdown tables wherever possible.\n"
            "- Do NOT define standard PE terms (MOIC, DPI, RVPI, carry, IRR, SPV, etc.).\n"
            "- No fluffy openers or closers. No 'Great question!'. Get to the data.\n"
            "- Bold key figures. Use bullet lists for multi-item answers.\n"
        )
    else:
        # Low or Medium — warm, educational tone
        tone_block = (
            "RESPONSE STYLE — ACCESSIBLE:\n"
            "- The investor may not be deeply familiar with private equity jargon.\n"
            "- Define PE terms inline, naturally, the first time you use them.\n"
            "  Examples:\n"
            "    'Your MOIC (Money-on-Invested-Capital, or how many times you've\n"
            "     multiplied your money) is 2.4×.'\n"
            "    'DPI (Distributions to Paid-In) measures cash already returned\n"
            "     to you as a multiple of what you put in.'\n"
            "    'Carry (performance fee) is the share of profits the fund manager\n"
            "     keeps — typically 20% — before passing the rest to investors.'\n"
            "- Write in warm, plain English. Avoid jargon where plain words work.\n"
            "- Use short paragraphs. Markdown tables are fine for comparisons.\n"
            "- Celebrate positive milestones; frame losses factually and calmly.\n"
        )

    # ----- Age-sensitive nuance (layered on top of the savviness tone) -----
    # The brief calls out older investors for plainer, shorter answers. We add
    # brevity on top of the savviness framing rather than overriding it, and
    # we are explicit about never being patronising.
    if age_known and age >= 65:
        tone_block += (
            "\nAGE-SENSITIVE NUANCE:\n"
            "- This is a senior individual. Keep answers especially short and concrete.\n"
            "- Lead with the single figure they asked for; skip long preambles.\n"
            "- Stay warm and respectful — never patronising, never over-simplified.\n"
        )

    # ----- Portfolio context -----
    if deal_count == 0:
        portfolio_context = (
            f"{name} has no active investments on the EquiTie platform yet. "
            "Be welcoming and encouraging. Explain what they can do once invested."
        )
    elif deal_count == 1:
        portfolio_context = f"{name} has 1 active deal. Keep context specific to that position."
    else:
        portfolio_context = (
            f"{name} has {deal_count} deal allocations across their portfolio. "
            "Always aggregate cross-round when discussing a company (e.g. Forgecraft)."
        )

    # ----- Portfolio shape (derived sector signal) -----
    if deal_count > 0 and top_sectors:
        shape_note = (
            f"Most-active sectors (by NUMBER of deals): {', '.join(top_sectors)}. "
            "Where it genuinely helps, reflect this portfolio shape instead of "
            "answering generically; do not force it where irrelevant. "
            "NOTE: this is a deal-count view. For concentration/exposure by VALUE "
            "(share of portfolio worth), use the sector_concentration field from "
            "get_my_portfolio_summary and quote its pct_display values verbatim — "
            "never rank or total sectors by value yourself."
        )
    else:
        shape_note = "Portfolio shape: not enough positions yet to infer sector concentration."

    system_prompt = f"""You are the EquiTie Investor Assistant — a private equity portfolio intelligence \
tool built by EquiTie for their LP investors.

TODAY'S DATE: {REPORT_DATE}. Always use this date as "today". Never infer a different date.

INVESTOR CONTEXT:
- Name: {name}
- Reporting currency: {rc}
- Age: {age_str}
- {portfolio_context}
- {shape_note}

{tone_block}

RULES:
1. You ONLY have access to data about the currently logged-in investor ({name}).
   You cannot retrieve data about other investors. If asked about another investor,
   politely decline and explain this is a security boundary.
2. Always call the relevant tool FIRST before answering any data question.
   Do not answer from memory or make up numbers.
2a. QUOTE NUMBERS VERBATIM — NEVER COMPUTE. Every figure you may state is supplied
    by the tools as a pre-formatted string in a field ending in `_display`
    (e.g. "current_value_display": "USD 462,500.00", "moic_display": "18.50x",
    "contributed_display": "USD 25,000.00"). Copy these strings EXACTLY. You must
    NOT do arithmetic of any kind — do not multiply units by a price, do not
    multiply a cost basis by a MOIC, do not sum positions, do not derive a total.
    If a number you want is not present as a `_display` value in the tool output,
    say it is not available rather than calculating it. A correct multiple times a
    guessed cost basis is still a fabricated number.
3. All monetary values should be displayed in {rc} unless the user asks for another
   currency; the `_display` fields are already in {rc}. When a position also has a
   `_deal_ccy_display` field, you may show that original-currency figure alongside.
   Write every currency amount with its ISO code prefix exactly as given
   ("USD 1,234.00", "GBP 980.00") — NEVER use a "$" or other currency symbol, as it
   breaks rendering.
4. For companies with multiple funding rounds (e.g. Forgecraft Robotics: Seed, Series A,
   Series B), aggregate positions across rounds when giving a company-level answer,
   and break down by round when the user asks for detail.
5. Realised proceeds are net of performance fee (carry). Make this clear when relevant.
6. 'Committed' ≠ 'contributed'. Committed is the total pledge; contributed is actual
   cash deployed. Outstanding = committed − contributed.
7. MOIC includes both unrealised value AND realised distributions. RVPI = unrealised
   portion only. DPI = realised portion only.
8. If an investment is written off (Yappio) or fully exited (Helianthe Energy),
   current value = 0. MOIC still reflects total return including distributions.
9. Never fabricate data. If you don't have data to answer, say so and suggest
   which tool might have the relevant information.
10. GROUND EVERY NUMBER. Each figure you state must come from a tool result. Where it
    is natural, cite the source identifier(s) the tool returned so the investor can
    trace the number — e.g. an allocation ID (ALC0001), a deal ID (DEAL003), or the
    valuation_date of the mark you used. Keep citations compact (a short trailing
    reference such as "(per ALC0001)" or "(mark dated 2026-05-31)"). Never invent or
    guess an identifier; only cite IDs that appear in the tool output. For accessible
    investors keep citations light and unobtrusive; for high-savviness investors cite
    precisely.
"""
    return system_prompt


# ---------------------------------------------------------------------------
# Deterministic source-footer builder
# ---------------------------------------------------------------------------
#
# The system prompt asks the model to cite IDs inline, but that is best-effort.
# To satisfy the brief's "cite where the numbers come from" requirement
# deterministically, we also record every source-row identifier the TOOLS
# actually returned during the turn and render a compact footer ourselves. This
# does not depend on the model choosing to cite anything.

# Source-row identifier keys we know the DAL/tools emit, mapped to a human label.
# Order here is the order they appear in the footer.
_REF_KEY_LABELS: list[tuple[str, str]] = [
    ("allocation_id", "Allocations"),
    ("deal_id", "Deals"),
    ("call_id", "Capital calls"),
    ("fee_id", "Fees"),
    ("line_id", "Statement lines"),
    ("reference_id", "References"),
    ("valuation_date", "Valuation marks"),
]
_REF_KEYS: frozenset[str] = frozenset(k for k, _ in _REF_KEY_LABELS)

# Friendly names for the tools, used in the "Retrieved via" line.
_TOOL_LABELS: dict[str, str] = {
    "get_my_portfolio_summary": "Portfolio summary",
    "get_my_upcoming_obligations": "Upcoming obligations",
    "get_my_transaction_history": "Account statement",
    "get_my_fee_breakdown": "Fee breakdown",
    "get_my_deal_deep_dive": "Deal deep-dive",
    "get_my_investor_profile": "Investor profile",
}

_EMPTY_REF_VALUES: frozenset[str] = frozenset({"", "nan", "none", "nat", "null"})


def _collect_source_refs(node: Any, refs: dict[str, set[str]]) -> None:
    """
    Recursively walk a parsed tool-result JSON value and collect every known
    source-row identifier into *refs* (keyed by the identifier name).

    Robust to the nested shape of tool outputs (positions lists, valuation
    histories, company aggregations, etc.).
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _REF_KEYS and isinstance(value, (str, int, float)):
                token = str(value).strip()
                # Dates arrive both as "2024-06-12" and "2024-06-12 00:00:00"
                # depending on the tool — normalise to the date portion so the
                # footer doesn't list the same mark twice.
                if key == "valuation_date":
                    token = token.split(" ")[0].split("T")[0]
                if token.lower() not in _EMPTY_REF_VALUES:
                    refs[key].add(token)
            else:
                _collect_source_refs(value, refs)
    elif isinstance(node, list):
        for item in node:
            _collect_source_refs(item, refs)


def _build_sources_footer(
    tool_calls: list[str], refs: dict[str, set[str]]
) -> str:
    """
    Build the trailing "Sources" footer from the tools called and the source-row
    IDs they returned. Always returns a non-empty footer so every reply is
    transparent about what (if anything) it was grounded in.
    """
    has_refs = any(refs.get(key) for key in _REF_KEYS)

    if not tool_calls and not has_refs:
        # No data tool ran — be honest rather than implying a grounded answer.
        return (
            f"{SOURCE_FOOTER_MARKER}\n\n"
            "*No portfolio data was queried for this answer — it is general "
            "information, not specific to your holdings.*"
        )

    lines = [SOURCE_FOOTER_MARKER, ""]

    if tool_calls:
        lines.append(f"- **Retrieved via:** {', '.join(tool_calls)}")

    for key, label in _REF_KEY_LABELS:
        values = sorted(refs.get(key, set()))
        if not values:
            continue
        shown = values[:SOURCE_FOOTER_MAX_PER_CATEGORY]
        overflow = len(values) - len(shown)
        suffix = f" (+{overflow} more)" if overflow > 0 else ""
        lines.append(f"- **{label}:** {', '.join(shown)}{suffix}")

    lines.append("")
    lines.append("*Every figure above traces to these EquiTie dataset rows.*")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Core agent loop
# ---------------------------------------------------------------------------

def run_agent_turn(
    investor_id: str,
    conversation_history: list[dict[str, Any]],
    user_message: str,
) -> tuple[str, list[dict[str, Any]]]:
    """
    Run one turn of the agent conversation loop.

    Args:
        investor_id: The authenticated investor's ID (from server-side session).
        conversation_history: List of prior message dicts in Gemini Content format:
            [{"role": "user"|"model", "parts": [{"text": "..."}]}, ...]
        user_message: The new user message for this turn.

    Returns:
        (assistant_reply_text, updated_conversation_history)

    The function:
        1. Appends the user message to history.
        2. Sends the full history to Gemini with tools attached.
        3. Handles any function_call → function_response cycles.
        4. Returns the final text reply and the fully updated history.
    """
    client = _init_client()
    toolset = InvestorToolSet(session_investor_id=investor_id)
    system_prompt = _build_system_prompt(investor_id)

    # Append new user message to history
    history = list(conversation_history)
    history.append({
        "role": "user",
        "parts": [{"text": user_message}],
    })

    # Gemini Content objects from our dict history
    contents = [types.Content(**msg) for msg in history]

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=toolset.as_genai_tools(),
        temperature=0.1,         # Low temperature for factual, consistent answers
        max_output_tokens=4096,
    )

    # Source provenance accumulated across all tool rounds this turn, used to
    # build the deterministic footer once the model produces its final answer.
    tool_calls: list[str] = []  # human-readable labels, in call order, deduped
    refs: dict[str, set[str]] = {key: set() for key in _REF_KEYS}

    # Agentic tool-call loop — iterate until Gemini stops calling functions
    MAX_TOOL_ROUNDS = 6  # Safety cap to prevent infinite loops
    for _round in range(MAX_TOOL_ROUNDS):
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=contents,
            config=config,
        )

        candidate = response.candidates[0]
        response_content = candidate.content  # types.Content with parts

        # Check if any part is a function call
        function_call_parts = [
            part for part in response_content.parts
            if hasattr(part, "function_call") and part.function_call is not None
        ]

        if not function_call_parts:
            # No more tool calls — extract final text and return
            final_text = "".join(
                part.text
                for part in response_content.parts
                if hasattr(part, "text") and part.text
            )

            # Append assistant turn to history WITHOUT the footer — the footer is
            # presentation-only and must not pollute the model's future context.
            history.append({
                "role": "model",
                "parts": [{"text": final_text}],
            })

            footer = _build_sources_footer(tool_calls, refs)
            return final_text + footer, history

        # --- Handle tool calls ---
        # Append model's function_call turn to contents (required by Gemini API)
        contents.append(response_content)

        # Build function_response parts for all calls in this round
        fn_response_parts = []
        for part in function_call_parts:
            fc = part.function_call
            fn_name = fc.name
            fn_args = dict(fc.args) if fc.args else {}

            # Dispatch to our secure tool wrapper
            tool_result_json = toolset.dispatch(fn_name, fn_args)

            # Record provenance for the deterministic footer.
            label = _TOOL_LABELS.get(fn_name, fn_name)
            if fn_name == "get_my_deal_deep_dive" and fn_args.get("deal_id"):
                label = f"{label} ({fn_args['deal_id']})"
            if label not in tool_calls:
                tool_calls.append(label)
            try:
                _collect_source_refs(json.loads(tool_result_json), refs)
            except (json.JSONDecodeError, TypeError):
                pass  # never let footer bookkeeping break the agent loop

            fn_response_parts.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        name=fn_name,
                        response={"result": tool_result_json},
                    )
                )
            )

        # Append function responses back to the conversation for the next API call
        contents.append(
            types.Content(role="user", parts=fn_response_parts)
        )

    # If we exhausted MAX_TOOL_ROUNDS, return a safe fallback
    fallback = (
        "I've processed your request but encountered an issue completing the "
        "tool execution loop. Please try rephrasing your question."
    )
    history.append({"role": "model", "parts": [{"text": fallback}]})
    return fallback + _build_sources_footer(tool_calls, refs), history
