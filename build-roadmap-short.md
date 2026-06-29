# EquiTie investor assistant: 6-month plan

This is the plan to grow the investor assistant from answering questions into the full relationship-manager bot in the iOS app. Most of what a relationship manager handles by email is the same few questions: balance, next capital call, where is my tax form, how am I doing, send my statement. The bot handles those under one rule: every number comes from code we can test, not from the model. It ships in stages and only touches money once it has been reliably correct at reading.

## 1. Scope

The goal for the six months is to move investor support from "email the relationship manager and wait" to an in-app assistant that handles most investor questions and routine work itself, reliably and within UK and EU rules, so the RM team can spend its time on judgement and relationships instead of the same repetitive questions. By the end the assistant is live to real investors across more than one firm: it answers anything about their portfolio, reaches out before deadlines, helps with onboarding and paperwork while a person checks the work, and gets payments ready that the investor approves.

It gets there in four stages, and each one ships only once the stage before it is solid. The numbers it reports never change between stages. What changes is how much it is allowed to do.

- It answers any question an investor has about their own portfolio: what it is worth, how a single holding is doing, what they owe, what they have got back after carry, the fees they pay, how a valuation has moved, and their account statement, plus questions about their own documents. The answers are personalised to the investor, cited, and in their own currency.
- It reaches out on its own: a reminder before a capital call or fee is due, a heads up when a holding is revalued, scheduled statements, and their tax documents.
- It helps with paperwork while a person checks it: onboarding and the identity and money-laundering checks, e-signatures, transfer requests, and drafting investor emails for the RM to review before they go out.
- It does the riskiest things only when the investor confirms: getting a capital-call payment ready that they approve with Face ID, and telling them about a new deal they qualify for, as information and not advice.

Some things always stay with a person: investment advice, approving any money or message that goes out, deciding who is eligible and what things are worth, and handling disputes. The bot does the legwork. People make the calls.

## 2. Architecture

![EquiTie Investor Assistant system design](architecture.png)

The model decides which deterministic tool to call and explains the result. It never computes a number, because a wrong figure in finance is unforgiving and you cannot unit-test a model's arithmetic. It also never sees an investor's personal details, because the prompt builder strips those before the model, which runs on a private in-region endpoint with no retention.

| Part | Tech |
|---|---|
| iOS client | Swift / SwiftUI |
| API + orchestration | Python + FastAPI |
| Agent loop | Thin in-house tool-calling loop |
| Database | PostgreSQL, one per firm, row-level security inside |
| Document search | pgvector inside Postgres |
| Cache + jobs | Redis + task queue |
| LLM | Provider-neutral, behind config |
| Identity | Managed provider (Auth0 / Cognito), JWT |
| Containers + orchestration | Docker images on Kubernetes (managed, EKS or GKE) |
| Infrastructure | Managed Postgres (RDS / Cloud SQL), object storage |
| Observability | OpenTelemetry |

Two decisions worth noting. Each firm gets its own database, the strongest tenant isolation, with a control-plane database mapping firm to database. The ledger inside each firm database is a reconciled copy of that firm's data from its fund admin, kept append-only so we keep a full history and can reproduce any past statement.

## 3. Data and integrations

Every firm already runs its own stack (one on Aztec, another on Carta, Affinity or Salesforce, and so on), and we integrate it rather than replace it. The data layer is a set of adapters, one connector per product, each normalising into one internal shape, so onboarding a firm is writing one more adapter. The fund admin is the firm's book of record. We hold a reconciled copy and a daily job checks it still matches, falling back to the last agreed figure on a break. Connections, each behind an adapter: fund admin, CRM, cap table, identity and AML, e-signature, banking, comms, and market and FX data. Data flows in for answering (adapter to ledger to engines to bot) and out for actions (the bot prepares, a person approves, it goes out through the product's own API, logged to an audit trail). The bot never writes to a firm's official books.

## 4. Compliance and AI safety

- **Grounded responses:** All financial calculations are performed by deterministic services. The LLM interprets and explains results, with every response including calculation dates and supporting source records.
- **Security & auditability:** Investor access is restricted to authenticated users, with complete audit trails for conversations, tool calls, and generated responses.
- **Human approval:** Money movement, compliance decisions, and investor communications always require explicit approval from the investor or an authorised relationship manager.
- **Quality & safety:** Automated evaluation validates financial calculations, citations, prompt injection resistance, and cross-investor isolation before every release.

## 5. Team

A lean technical team, each role brought in when its phase needs it. Compliance and security are fractional or external, not engineering headcount.

| Role | Lands | For |
|---|---|---|
| Tech lead / staff eng | M0 | architecture, ledger, orchestration, eval |
| Backend x2 | M0,M1 | engines, integrations, reconciliation, admin panel,adapter feeds and reconciliation pipelines  |
| iOS engineer | M1 | the native app |
| Full Stack Engineer | M0 | Build the admin dashboards which are web apps |
| Designer (contract) | M0 | Design UI and UX |
| Product Owner/Tester | M0 | Determine requirements and sprint planning, can also be leveraged to test the app |



## 6. Timeline

![Six-month plan](gantt.png)

- Foundation and de-risk (M0 to 1): stand up the core, and prove the two risky unknowns (clean fund-admin data, and where the advice line sits). Ships grounded Q&A behind login.
- Answers in the app (M1 to 2): the iOS chat with cited answers and performance, plus questions over the investor's documents. Ships investors self-serving their account.
- Proactive and reporting (M2 to 3.5): reminders, scheduled statements and tax documents, with monitoring and red-team live. Ships the bot reaching out.
- Assisted workflows (M3.5 to 5): onboarding, e-signature and transfers, each with a person checking. Ships gated paperwork.
- Guarded action, then GA (M5 to 6): capital-call payment prep the investor confirms, then a phased launch. Ships general availability.

Testing, compliance and the integrations run through every phase rather than a stage at the end, and money movement is last because the bot earns it only after months of being correct underneath.

## 7. Risks, build vs buy, cost

Main risks, in order of severity, each with the control that holds it off:

| Risk | Mitigation |
|---|---|
| Showing a stale or wrong number | Deterministic compute, reconciliation against the fund admin, an as-of date on every figure |
| Leaking across firms or investors | Per-firm databases, row-level security, ids from a token the model cannot reach, tested isolation |
| Investor data reaching a third-party model | PII stripping before the model, in-region deployment with no retention, on-prem option |
| A file-based or stale fund admin | The P0 spike to prove it, drift alerts, last-good fallback |
| Drifting into advice or misstating performance | The advice-line classifier, a human gate, performance shown net |
| Over-automation getting ahead of trust | The trust gradient, human approval on anything that moves money or goes out |

Build vs buy: buy what the market already does well and is not our edge, and build the few things that are.

| Decision | Capability | Why |
|---|---|---|
| Buy | Fund admin, identity, e-signature, KYC / AML, banking and payments, comms, cap table, market and FX data | Mature vendors exist and it is not our edge; rebuilding adds cost without differentiation |
| Buy & integrate | The base LLM, vector search, monitoring | Core AI capability, but the edge is the grounding and orchestration around it, not the model itself |
| Build (the moat) | The ledger and calculation engines, integration adapters and reconciliation, the safety and compliance layer, the iOS experience | These decide correctness, auditability and the investor experience — the primary areas of differentiation |


With budget not the real constraint, the spend goes on correctness, not on saving inference pennies. Success shows up as the share of investor questions answered without a person, RM hours saved, time to fund a capital call, time to onboard, and how fast a new valuation reaches investors.
