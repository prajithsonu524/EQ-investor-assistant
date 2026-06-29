from __future__ import annotations

import json
from typing import Any

import google.genai as genai
import google.genai.types as genai_types

import dal


class InvestorToolSet:
    """
    A collection of LLM-callable tools scoped to a single authenticated investor.

    The `investor_id` is bound at construction time from the server-side session.
    All public methods below are exposed to the Gemini model.  None of them
    accept `investor_id` as a parameter — the model literally cannot request
    another investor's data through these tools.
    """

    def __init__(self, session_investor_id: str) -> None:
        # Private — never serialised into a tool schema or prompt
        self._investor_id = session_investor_id

    # ------------------------------------------------------------------
    # Tools exposed to the LLM
    # ------------------------------------------------------------------

    def get_my_portfolio_summary(self) -> str:
        """
        Retrieve a comprehensive portfolio summary for the currently logged-in investor.

        Returns high-level portfolio metrics (total committed capital, contributed
        capital, outstanding commitments, current portfolio value, realised proceeds,
        MOIC, DPI, RVPI) and a breakdown by individual allocation and by company
        (aggregating across multiple funding rounds of the same company).

        Use this tool when the user asks ANY of the following:
        - "What is my portfolio worth?" / "What are my investments?"
        - "What is my MOIC / DPI / RVPI?"
        - "How much have I invested / committed?"
        - "Show me my holdings" / "Give me an overview"
        - "What's my biggest sector concentration / exposure?" (use the
          sector_concentration field — do NOT compute it yourself)
        - Anything about portfolio performance, total value, or a list of positions.

        Returns:
            A JSON string containing:
            - reporting_currency: the investor's home currency
            - total_committed_rc, total_contributed_rc, total_outstanding_rc
            - total_current_value_rc, total_realised_net_rc
            - portfolio_moic, portfolio_dpi, portfolio_rvpi
            - positions: list of per-deal allocations with per-allocation metrics
            - company_positions: positions aggregated by company (cross-round)
            - sector_concentration: sectors ranked by share of current value,
              each with pct_display and current_value_display (the grounded,
              value-weighted concentration view — quote these verbatim)
            - zero_holdings: True if the investor has no allocations yet
        """
        result = dal.get_portfolio_summary(self._investor_id)
        return json.dumps(result, default=str)

    def get_my_upcoming_obligations(self) -> str:
        """
        Retrieve all outstanding financial obligations for the currently logged-in investor.

        Returns unpaid capital calls and upcoming/overdue fees, sorted by due date.
        Amounts are provided in both deal currency and the investor's reporting currency.

        Use this tool when the user asks ANY of the following:
        - "What do I owe?" / "What payments are coming up?"
        - "Do I have any capital calls?" / "When is my next call?"
        - "Are any fees due?" / "Am I overdue on anything?"
        - "What are my upcoming commitments / obligations?"
        - Anything about future cash out-flows or scheduled payments.

        Returns:
            A JSON string containing:
            - reporting_currency
            - total_obligations_rc: sum of all outstanding amounts
            - capital_calls: list of {call_id, deal_id, due_date, days_until_due,
                             amount_deal_ccy, deal_currency, amount_rc, status}
            - fees: list of {fee_id, fee_type, deal_id, due_date, days_until_due,
                    amount_deal_ccy, deal_currency, amount_rc, status}
        """
        result = dal.get_upcoming_obligations(self._investor_id)
        return json.dumps(result, default=str)

    def get_my_transaction_history(self) -> str:
        """
        Retrieve the full account statement for the currently logged-in investor.

        Returns all past transactions: capital contributions, management fees,
        structuring fees, admin fees, exit proceeds, and secondary sale proceeds.
        Amounts are signed: negative = cash out by investor, positive = cash in.
        All amounts are provided in both original deal currency and reporting currency.

        Use this tool when the user asks ANY of the following:
        - "Show me my transaction history" / "What have I paid?"
        - "How much have I received in distributions?"
        - "What fees have I been charged?"
        - "Walk me through my cashflows" / "Account statement"
        - Anything about past payments, receipts, or cashflow history.

        Returns:
            A JSON string containing:
            - reporting_currency
            - total_contributed_rc, total_fees_paid_rc, total_distributions_received_rc
            - net_cashflow_rc
            - transactions: list of statement lines sorted by date descending,
                each with {line_id, date, type, deal_id, company_name, round,
                amount, currency, amount_rc, reference_id}
        """
        result = dal.get_transaction_history(self._investor_id)
        return json.dumps(result, default=str)

    def get_my_fee_breakdown(self) -> str:
        """
        Retrieve a per-deal fee breakdown for the currently logged-in investor,
        comparing their negotiated (effective) rates against deal standard rates.

        Use this tool when the user asks ANY of the following:
        - "What fees am I paying?" / "What's my management fee?"
        - "Did I get a discount on fees?" / "What carry rate do I pay?"
        - "Compare my fees to the standard" / "Do I pay structuring fees?"
        - Anything about fee rates, discounts, carry, admin fees, or structuring fees.

        Returns:
            A JSON string with a fee_summary list, each item containing:
            - deal_id, company_name, round
            - fee_discount: Yes/No
            - effective_* vs std_* for mgmt, performance, structuring, admin fees
        """
        result = dal.get_fee_breakdown(self._investor_id)
        return json.dumps(result, default=str)

    def get_my_deal_deep_dive(self, deal_id: str) -> str:
        """
        Retrieve granular detail for a specific deal in the currently logged-in
        investor's portfolio, including full valuation history, all capital calls,
        all fees, and all distributions.

        Use this tool when the user asks ANY of the following:
        - "Tell me more about deal X" / "Deep dive on [company name] [round]"
        - "What is the valuation history of X?" / "How has X performed?"
        - "What calls have been made on X?" / "What fees did I pay on X?"
        - "What distributions have I received from X?"

        Args:
            deal_id: The deal identifier, e.g. "DEAL001". Ask the user to clarify
                     which round if they mention a company with multiple deals.

        Returns:
            A JSON string with allocation details, valuation_history,
            capital_calls, fees, and distributions for the specified deal.
        """
        result = dal.get_deal_deep_dive(self._investor_id, deal_id)
        return json.dumps(result, default=str)

    def get_my_investor_profile(self) -> str:
        """
        Retrieve the profile of the currently logged-in investor, including
        personal details, KYC status, deal count, and top invested sectors.

        Use this tool when the user asks ANY of the following:
        - "Who am I?" / "What are my details?"
        - "What sectors do I invest in most?"
        - "How many deals am I in?"
        - "What is my KYC status?" / "What currency am I reporting in?"

        Returns:
            A JSON string with investor_name, country, reporting_currency,
            kyc_status, deal_count, top_sectors, tech_savviness, etc.
        """
        result = dal.get_investor_profile(self._investor_id)
        return json.dumps(result, default=str)


    def as_genai_tools(self) -> list[genai_types.Tool]:
        """
        Return a list of Gemini-compatible Tool objects wrapping the safe methods.

        The tool declarations are built from the method docstrings and type hints.
        The LLM uses these declarations to decide when to call each tool.
        """
        # All no-arg tools share the same empty-object parameter schema
        _empty = genai_types.Schema(type="OBJECT", properties={})

        tool = genai_types.Tool(
            function_declarations=[
                genai_types.FunctionDeclaration(
                    name="get_my_portfolio_summary",
                    description=(
                        "Get the currently logged-in investor's portfolio overview: "
                        "total value, MOIC, DPI, RVPI, per-deal positions, "
                        "cross-round company aggregations, and sector_concentration "
                        "(sectors ranked by share of current value)."
                    ),
                    parameters=_empty,
                ),
                genai_types.FunctionDeclaration(
                    name="get_my_upcoming_obligations",
                    description=(
                        "Get all outstanding capital calls and upcoming/overdue fees "
                        "for the currently logged-in investor, sorted by due date."
                    ),
                    parameters=_empty,
                ),
                genai_types.FunctionDeclaration(
                    name="get_my_transaction_history",
                    description=(
                        "Get the full account statement (contributions, fees, "
                        "distributions) for the currently logged-in investor."
                    ),
                    parameters=_empty,
                ),
                genai_types.FunctionDeclaration(
                    name="get_my_fee_breakdown",
                    description=(
                        "Get per-deal fee rates and compare the investor's negotiated "
                        "rates against deal standard rates — management, performance "
                        "(carry), structuring, and admin fees."
                    ),
                    parameters=_empty,
                ),
                genai_types.FunctionDeclaration(
                    name="get_my_deal_deep_dive",
                    description=(
                        "Get granular details for one specific deal in the investor's "
                        "portfolio: valuation history, capital calls, fees, and distributions."
                    ),
                    parameters=genai_types.Schema(
                        type="OBJECT",
                        properties={
                            "deal_id": genai_types.Schema(
                                type="STRING",
                                description='The deal ID, e.g. "DEAL001".',
                            )
                        },
                        required=["deal_id"],
                    ),
                ),
                genai_types.FunctionDeclaration(
                    name="get_my_investor_profile",
                    description=(
                        "Get the currently logged-in investor's profile: name, country, "
                        "reporting currency, KYC status, deal count, top sectors."
                    ),
                    parameters=_empty,
                ),
            ]
        )
        return [tool]

    def dispatch(self, function_name: str, function_args: dict[str, Any]) -> str:
        """
        Dispatch a Gemini function call to the appropriate method.

        Called by the agent loop when Gemini returns a function_call response part.

        Args:
            function_name: Name of the function Gemini wants to call.
            function_args: Arguments extracted from the function_call part.

        Returns:
            JSON string result to feed back to Gemini as a function response.

        Raises:
            ValueError: If the function_name is not a registered safe tool.
        """
        dispatch_map: dict[str, Any] = {
            "get_my_portfolio_summary": self.get_my_portfolio_summary,
            "get_my_upcoming_obligations": self.get_my_upcoming_obligations,
            "get_my_transaction_history": self.get_my_transaction_history,
            "get_my_fee_breakdown": self.get_my_fee_breakdown,
            "get_my_deal_deep_dive": self.get_my_deal_deep_dive,
            "get_my_investor_profile": self.get_my_investor_profile,
        }

        if function_name not in dispatch_map:
            # Return a safe error string — do not raise (it would crash the agent loop)
            return json.dumps({"error": f"Unknown tool: {function_name!r}"})

        fn = dispatch_map[function_name]

        # Only get_my_deal_deep_dive takes arguments
        if function_name == "get_my_deal_deep_dive":
            return fn(**function_args)
        return fn()
