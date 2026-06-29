# EquiTie Investor Assistant

A conversational AI assistant that answers an EquiTie investor's questions about their own private-equity portfolio. It is grounded in the provided dataset, personalised to the individual, and built so the numbers are always computed by deterministic code rather than by the language model.

Ask it things like "What is my portfolio worth?", "What are my upcoming capital calls?", "How much have I really made on Forgecraft across all three rounds?", or "What fees am I paying versus the standard?", and get an answer that cites the rows it came from.

---

## Quick start

```bash
# 1. Create and activate a virtualenv (Python 3.12)
python3 -m venv .venv && source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Add your Gemini API key
echo "GOOGLE_API_KEY=your_key_here" > .env

# 4. Run the app
streamlit run app.py
```

Pick an investor from the sidebar dropdown (this stands in for authenticated login) and start chatting. The report date is fixed at 2026-06-25 for all current and upcoming calculations, as the brief specifies.

Run the tests:

```bash
pytest -q          # 25 deterministic checks over the financial edge cases and the grounding verifier
```

---

## What it answers

- Portfolio overview: holdings, current value, committed versus contributed, and MOIC.
- A single position: current value, cost basis, and the share price the investor paid, including a company held across several rounds.
- Obligations: upcoming and overdue management or admin fees, and upcoming capital calls.
- Realised outcomes: distributions and exits, shown net of the performance fee (carry).
- Fees: what the investor pays on a deal, the standard schedule, and any negotiated discount.
- Valuations: how a company's valuation has moved over time and what that does to the investor's MOIC.
- Account statement: a plain-language summary of contributions, fees, and distributions.

---

## Architecture

A clean four-layer separation (input, data, model reasoning, output) so the part that must be correct, the maths, never depends on the part that is probabilistic, the model.

```
┌──────────────┐   user text    ┌──────────────┐   tool call    ┌──────────────┐
│   app.py     │ ─────────────► │   agent.py   │ ─────────────► │   tools.py   │
│  Streamlit   │                │   Gemini     │                │  Secure tool │
│  chat UI +   │ ◄───────────── │  orchestration ◄──────────────│  wrapper     │
│  SQLite hist │   final text   │  loop        │  JSON result   │ (IDOR-safe)  │
└──────────────┘                └──────────────┘                └──────┬───────┘
                                                                       │ calls
                                                                ┌──────▼───────┐
                                                                │    dal.py    │
                                                                │ deterministic│
                                                                │ Pandas maths │
                                                                └──────┬───────┘
                                                                       │ reads
                                                                ┌──────▼───────┐
                                                                │  data/*.csv  │
                                                                └──────────────┘
```

| File | Responsibility |
|---|---|
| `config.py` | Global constants: report date, model name, fee-type and status literals. |
| `dal.py` | Data access layer. All financial logic (MOIC, DPI, RVPI, FX, current value, sector concentration) is deterministic Pandas. The model never touches raw data or does arithmetic, and every figure is also returned pre-formatted as a string the model quotes verbatim. |
| `tools.py` | Secure tool wrapper. Exposes a fixed set of zero or one argument tools to the model, each bound to one authenticated `investor_id`. |
| `agent.py` | Orchestration. Builds a personalised system prompt, runs the Gemini function-calling loop, and feeds tool results back until a final answer is produced. |
| `app.py` | Presentation. Streamlit chat UI with multi-session SQLite persistence (ChatGPT-style conversation list). |
| `verification.py` | Grounding check. Flags any number in a reply that does not trace back to a tool result. |
| `test_dal.py`, `test_verification.py` | Verification suite. 25 assertions over the dataset's edge cases and the grounding check. |

### How a turn flows

1. `app.py` captures the message and the active `investor_id` (server-side).
2. `agent.py` builds a personalised system prompt for that investor and sends the conversation and tool declarations to Gemini.
3. Gemini decides which tool to call (for example `get_my_portfolio_summary`). The call carries no `investor_id`, because the identity is bound server-side in `tools.py`.
4. `dal.py` computes the answer from the CSVs and returns structured JSON with pre-formatted figures.
5. Gemini turns the JSON into a personalised, cited reply, quoting the pre-formatted numbers rather than recomputing them.

---

## AI models and APIs used, and why

Google Gemini (`gemini-3.5-flash`) via the `google-genai` SDK, used for intent routing, native function calling, and natural-language generation. Chosen because:

- Native function calling maps cleanly onto the "model routes, code computes" design. The model selects a tool, it never produces a number itself.
- For this design what matters is function-calling reliability and speed, not raw reasoning, and a Flash-class model is fast and cheap for the several tool round-trips a question needs.
- Accuracy lives in `dal.py`, so a Pro-class model's heavier reasoning would be wasted spend. The model name is centralised in `config.py:MODEL_NAME` and is trivial to swap.

The code itself was built with Claude Code. See `ai-workflow.md` for the build-time AI workflow.

---

## Design principles

1. Deterministic financial logic, never the model. Every figure (MOIC, DPI, current value, FX) is computed in `dal.py`. The model routes and explains, and is instructed never to calculate or answer from memory. The tools hand back pre-formatted strings the model quotes word for word, so it cannot reformat or recompute a value.
2. Grounding, with a check. The system prompt requires every number to come from a tool result and to cite the source id (allocation id, deal id, or valuation date). `verification.py` flags any number in a reply that does not trace back to a tool result.
3. IDOR prevention by design. `InvestorToolSet` captures `investor_id` at construction from the server-side session. No tool the model can call accepts `investor_id` as a parameter, so prompt injection cannot reach another investor's data. This is asserted in the tests.
4. Personalisation changes tone, never numbers. `tech_savviness`, `age`, deal count, and most-active sectors shape verbosity, jargon, brevity, and framing. The underlying figures are identical for every investor.
5. Multi-currency correctness. All FX routes through USD (source to USD to target) from a single `fx_rates.csv` snapshot, with no direct cross-pair shortcuts.

### Personalisation in detail

| Signal | Source | Effect on the answer |
|---|---|---|
| `tech_savviness` | `investors.csv` | High gives terse, data-dense answers with no jargon definitions. Low or Medium gives warm prose with inline definitions of MOIC, DPI and carry. |
| `age` | `investors.csv` (blank for entities) | Senior individuals (65+) get extra brevity and lead-with-the-number framing, never patronising. |
| deal count | derived (count of allocations) | Drives the opening framing and whether cross-round aggregation guidance is emphasised. |
| top sectors | derived (allocations to deals to company sector) | The assistant reflects the investor's portfolio shape and concentration where it genuinely helps. |

---

## Edge cases handled

All of the traps from the Dataset Guide are implemented and covered by tests:

| Edge case | Handling |
|---|---|
| Same company, multiple rounds (Forgecraft x3) | `company_positions` aggregates by `company_id`, not by name |
| Per-investor share-price discount | Cost basis uses each allocation's `effective_share_price` |
| Multi-currency | Every value is FX-converted via USD before summing |
| Committed is not contributed | Reported separately, outstanding = committed minus contributed |
| Pending or unfunded (Grace Okafor) | `contributed = 0` gives MOIC of None, not zero, and a KYC banner is shown |
| Zero holdings (Henrik, Lara) | `zero_holdings` path gives a welcome state, chat still available |
| Exit (Helianthe) | Current value 0, MOIC = realised distributions over contributed |
| Write-off (Yappio) | Current value 0, MOIC reflects the loss |
| Down round (Qubrium Series B) | Latest mark drives value, MOIC can be below 1x |
| Standard versus per-allocation fee discount | Effective rates from `allocations`, compared to the deal `std_*` rates |
| Performance fee on distributions | Net = gross minus carry at the allocation's effective rate |
| Admin fee billed in USD on non-USD deals | Fee currency read from `fees.currency`, not the deal currency |
| Partial secondary (Tallybook 30%) | Realised and unrealised coexist, live units = units times (1 minus the realised fraction) |
| Sector concentration | Value-weighted across current holdings, returned as a grounded field, not computed by the model |

---

## Assumptions

- The investor is already authenticated. The sidebar dropdown is a stand-in for OAuth or SSO. In production `investor_id` comes from a verified token, never user input.
- "Today" is the fixed report date 2026-06-25.
- Upcoming obligations means capital calls plus Management and Admin fees with status Upcoming or Overdue. Structuring fees are one-time charges at close and are excluded.
- Distribution amounts in the data are already net of the performance fee at the allocation's effective carry rate.
- FX is a single snapshot as of the report date, with no historical FX.

---

## Known limitations

- No IRR or XIRR yet. MOIC, DPI and RVPI only. IRR needs a dated cashflow series (`capital_calls` plus `distributions`) and is on the roadmap.
- The grounding check (`verification.py`) is tested but not yet wired into the live response path. It is a test-time guard today, not a runtime block. Wiring it into every reply is the top next step (see `ai-workflow.md`).
- Citations are produced by the model, enforced by the prompt and by the pre-formatted figures, not verified at runtime on every sentence.
- The SQLite chat store is single-writer and local. Fine for the demo, replaced by a managed store in production (see `build-roadmap.md`).
- Conversation history is unbounded, so a long session could eventually exceed the model's context window. Token-based pruning is planned.
- A single active user is assumed in the demo, with no concurrency hardening.

---

## Repository layout

```
.
├── app.py                  # Streamlit UI + SQLite chat persistence
├── agent.py                # Gemini orchestration + personalised prompt
├── tools.py                # Secure, investor-scoped tool wrapper (IDOR-safe)
├── dal.py                  # Deterministic financial logic over Pandas
├── verification.py         # Grounding check (flags ungrounded numbers)
├── config.py               # Constants (report date, model, literals)
├── test_dal.py             # Edge-case verification suite
├── test_verification.py    # Grounding-check tests
├── requirements.txt
├── data/                   # The provided CSV dataset
├── Dataset Guide.md        # Schema and edge-case guide (provided)
├── ai-workflow.md          # How AI was used to build this (required)
├── build-roadmap.md        # Six-month plan, full version
├── build-roadmap-short.md  # Six-month plan, condensed
└── architecture.png        # System-design diagram used in the roadmap
```
