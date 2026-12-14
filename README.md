<div align="center">

<h1>CampaignIQ</h1>
<p><strong>Evidence-driven AI for campaign budget allocation</strong></p>
<p><em>Every marketing dollar backed by evidence.</em></p>

<p>Give CampaignIQ a budget, a qualifying business outcome, and a decision date. It returns the ads and placements to fund, the money to hold back, and the source records behind each choice.</p>

<p>
  <img src="assets/badge-python.svg" alt="Python 3.11+">
  <img src="assets/badge-sqlite.svg" alt="Evidence stored in SQLite">
  <img src="assets/badge-gemini.svg" alt="Google Gemini is opt-in">
</p>

[Architecture](#architecture) · [Features](#core-capabilities) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Evaluation](#independent-evaluation) · [Design principles](#design-principles)

</div>

## Why CampaignIQ?

In the worked Boston campaign, a video brought in fulfilled first orders at **$6 each**. The text ad cost **$9 per order**. Choosing on cost alone would have funded the video. But 12% of its cohort uninstalled within seven days, above the client's 10% ceiling. The text ad passed at 4% and earned the Boston allocation. Across Boston and Seattle, the plan authorized **$165 of $180**. [Worked request](dataset/sample_marketing_requests.csv) · [Worked plan](dataset/sample_output.csv)

| Deterministic engine | Optional AI interpretation |
| --- | --- |
| Python reconstructs confirmed outcomes, computes returns, checks limits, and allocates spend to the cent. | Gemini can clarify an ambiguous test request or inspect a selected image, video frame, or audio segment. Validated observations carry their source. |

> **Python decides the numbers. Gemini understands the semantics. The evaluator verifies the decision.**

| Offline scored run | Independent verdicts | Worked examples |
| --- | --- | --- |
| 500 plans · 0 model calls | 423 pass · 77 review · 0 fail | 37/37 allocation and balance matches |

[Per-case verdicts](code/evaluation/evaluation.md) · [Measured API usage](code/evaluation/usage_report.md) · [Worked regression](code/docs/JUDGE_AUDIT.md#worked-evidence-and-measured-changes)

## Architecture

<p align="center">
  <img src="assets/Architecture.png" width="650" alt="Marketing request flows through intent parsing, evidence retrieval, metrics, constraints, allocation, and creative analysis. An independent evaluator checks the plan and its trace.">
</p>

The planning API owns the decision. It returns a validated plan and the evidence used to build it. The batch runner writes the CSV and JSONL trace. A separate evaluator then opens the original databases to check both artifacts. [Planner entry point](code/agent.py) · [Evaluator entry point](code/evaluation/main.py)

### What makes it different

| Decision | A naive LLM-only approach | CampaignIQ |
| --- | --- | --- |
| Which numbers count? | Rank the latest totals in the prompt. | Rebuild the snapshot available on the decision date and match the client's qualifying event. |
| Where does the next dollar go? | Rank ads by one blended rate. | Compare eligible ad/scope pairs and consume shared capacity across placements. |
| What if nothing qualifies? | Spread the balance across the remaining ads. | Return an explicit unallocated balance and record each exclusion. |
| Did the creative cause the lift? | Attribute the better arm's result to its most visible edit. | Inspect assignment, audience, and every changed variable before crediting an individual edit. |
| Can a reviewer reproduce it? | Read the generated explanation. | Follow original source IDs and independently recompute checks from the release. |

### Core capabilities

| Capability | Decision it supports |
| --- | --- |
| Evidence retrieval and timing | Read campaign briefs and scope-linked delivery, outcome, and secondary reports. Select the latest visible snapshot for each measurement. |
| Metrics and unit economics | Calculate cost per qualifying outcome, confirmed outcomes per dollar, and net contribution under the client's signed terms. Pool counts before computing rates. |
| Constraints and allocation | Apply eligibility, secondary floors or ceilings, shared caps, fulfillment capacity, and reserve rules. Handle divisible spend and fixed bookings. |
| Creative and comparisons | Read copy and calls to action, inspect selected media when available, reconstruct test arms, and price a proposed follow-up against the remaining budget. |
| Audit and recovery | Trace the source IDs, rejected placements, calculations, and usage for each request. Resume a matching run from a SQLite checkpoint. |

## How it works

1. **Read the brief.** Extract the objective, budget, success event, secondary limit, and any special authorization.
2. **Retrieve the evidence.** Resolve the case scope, client ads, delivery IDs, and comparison arms. Keep peer ads separate.
3. **Freeze the reporting window.** Apply the request's `as_of` to deliveries, snapshots, settlement dates, and spending limits.
4. **Calculate performance.** Compute qualifying outcomes, weighted rates, unit economics, and any applicable bounds.
5. **Check each placement.** Test eligibility, reporting maturity, limits, and remaining capacity before ranking it.
6. **Allocate the budget.** Use marginal ranking, minimum-cost flow, or fixed-booking enumeration as the constraints require. Reconcile the balance in cents.
7. **Explain the choice.** Inspect relevant creatives, analyze completed tests, and assess future experiments separately from today's rollout.
8. **Verify the plan.** Validate the CSV and use the independent evaluator to check it against the original evidence.

### Temporal safety

Consider a request with a **June 10** cutoff. Three reports about the same campaign can have different uses on that date.

| Evidence available to the analyst | Treatment on June 10 |
| --- | --- |
| June 8 report, settled June 9 | Eligible for confirmed metrics if it matches the delivery and event. |
| June 9 report, settles June 12 | Visible but pending. A provisional count cannot authorize confirmed performance. |
| June 12 revision to the June 8 report | Excluded. Use the latest applicable snapshot published by June 10. |

A settled count of zero is evidence. A missing count stays undefined. This distinction matters both for a cost-per-outcome denominator and for a client who authorizes a new test only after a measured zero. [Snapshot selection](code/tools/report_selection.py)

### A/B testing intelligence

Start with both arm IDs and every delivery assigned to them. Reconstruct the primary and secondary results, then check assignment and what changed. With comparable assignment, a fixed audience, placement, and offer make a single opening-shot change interpretable. If both the copy language and audience language changed, the measured difference belongs to that combination.

For a proposed test, the planner states the switch rule, prices both arms and setup fees, and checks whether delivery **and settlement** fit the deadline. A feasible future test still has a separate funding decision. [Comparison and test design](code/README.md#comparison-analysis-and-test-design)

### AI where it matters

| Task | Implementation |
| --- | --- |
| Interpret a request | Python handles recognized requirements. A bounded Gemini call can suggest an intent for an ambiguous future-test question. The planner checks the hint against the question. |
| Inspect creative evidence | Python reads catalog copy and CTA. Gemini can inspect selected image bytes, source-timestamped video frames, and relevant audio. Missing observations remain explicit. |
| Recommend and compare | The planner combines available observations, delivery metrics, and test design to propose edits or follow-ups. Python reconstructs comparison arms and their results. |
| Authorize money | Python computes financial metrics, applies hard constraints, and reconciles the budget. Model observations cannot rewrite those amounts. |

SQL retrieval and deterministic parsing precede any need for media interpretation. The provider caches validated responses. Creative observations are reusable by asset hash, model, prompt, schema, and extraction settings. Live batches require explicit call and input allowances, pace requests, and stop on quota exhaustion. The measured scored run used offline mode. [Provider configuration](code/README.md#gemini-opt-in) · [Creative inspection](code/README.md#creative-inspection)

## Quick start

Clone the repository and run the worked examples first. Use Python 3.11 and keep the supplied `dataset/` beside `code/`. The default offline workflow needs no API key.

```bash
git clone https://github.com/AbhisekhNayek/hackerrank-orchestrate-december26.git
cd hackerrank-orchestrate-december26
```

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m pip install -r code/requirements.txt
```

**macOS or Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r code/requirements.txt
```

### Run CampaignIQ

| From the repository root | Result |
| --- | --- |
| `python code/main.py --sample` | Write 37 worked-case plans to `.campaigniq-cache/sample.csv`. |
| `python code/main.py --case-id case_01` | Inspect the Boston and Seattle example in `.campaigniq-cache/case_01.csv`. |
| `python code/main.py` | Plan all 500 scored requests and write `output.csv` and `code/traces/scored.jsonl`. |
| `python code/main.py --offline` | Force the scored run to use local evidence and any available validated observations. |

<details>
<summary>Enable optional Gemini interpretation</summary>

Copy the [configuration template](code/.env.example) to `.env` at the repository root and set the following locally. The value below is a placeholder.

```dotenv
CAMPAIGNIQ_MODE=gemini
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_API_KEY=your_api_key_here
```

Planning defaults to zero live calls. Set `--intent-calls` or `--creative-calls` plus `--creative-rpm` and `--creative-input-tokens` for an authorized live batch, using the limits available to your project. [Live run controls](code/README.md#creative-inspection)

</details>

### Output contract

```text
500 requests → cutoff-valid evidence → metrics and allocation → validated plans → output.csv
```

Each row identifies one request. The five JSON columns contain compact arrays of objects. Empty collections use `[]`, undefined values use `null`, and measured zeros use `0`. Allocations plus unallocated budget must equal the request budget.

```csv
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

[Published field definitions](dataset/output_json.md) · [Data contract](code/docs/DATA_CONTRACT.md)

## Independent evaluation

The evaluator reads the submitted rows, agent traces, and original release records. It checks citations and cutoffs, reconstructs qualifying outcomes and secondary rates, verifies eligibility and spending limits, and reconciles budgets. Comparison and creative checks flag unsupported attribution, missing inspection, and evidence that needs human judgment.

| Verified check | Result |
| --- | ---: |
| Automated test suite | **108 passed** |
| Worked allocations and balances | **37/37 cases** · **59/59 funded placements** |
| Published decision metrics | **270/270 matched** |
| Checked comparison identities, arms, and published feasibility fields | **9/9 matched** |
| Local scored evaluation | **423 PASS · 77 REVIEW · 0 FAIL** |
| Scored run usage | **0 API calls · 0 tokens · $0.00 estimated API cost** |

**What remains open.** The 77 review cases involve creative clearance, uninspected media, or forecasts over multiple deliveries. The evaluator cannot certify every visual claim or portfolio optimum. These numbers describe local checks. [Evaluation report](code/evaluation/evaluation.md) · [Usage report](code/evaluation/usage_report.md) · [Audit limitations](code/docs/JUDGE_AUDIT.md)

### Reproduce the checks

- [x] Deterministic arithmetic and historical `as_of` filtering
- [x] Structured CSV validation and original evidence IDs
- [x] Per-request JSONL traces and independent evaluation

Run from the repository root with the environment active. The final command evaluates the CSV and trace from the scored run immediately above it.

```bash
python -m unittest discover -s code -p "test_*.py"
python code/main.py --offline
cd code
python -m evaluation.worked_metrics
python -m evaluation.main
```

## Engineering reference

| Layer | Implementation |
| --- | --- |
| Runtime and validation | Python 3.11+, Pydantic 2.12.5 |
| Retrieval and state | SQLite for evidence, response caching, and checkpoints |
| Optimization | Python integer cents and exact ratios, with capacity-aware flow and fixed-booking search |
| Optional AI and media | Google Gen AI SDK 2.19.0 and FFmpeg via `imageio-ffmpeg` 0.8.2 |
| Verification | Python `unittest`, CSV contract checks, JSONL traces, and per-case Markdown verdicts |

[Dependency pins](code/requirements.txt)

<details>
<summary>Repository map</summary>

```text
.
├── assets/             # Documentation graphics
├── code/
│   ├── main.py         # Batch and single-request CLI
│   ├── agent.py        # Planning API
│   ├── schemas.py      # Typed requests, metrics, and plans
│   ├── engine/         # Allocation, financial metrics, creative review, tests of campaign variants
│   ├── tools/          # Source retrieval, media extraction, and checkpoints
│   ├── providers/      # Gemini, mock provider, and response cache
│   ├── prompts/        # Versioned prompts and reply schemas
│   ├── evaluation/     # Independent evaluator and measured reports
│   ├── tests/          # Automated and adversarial tests
│   ├── traces/         # Generated execution traces
│   └── docs/           # Data contract, case taxonomy, and judge audit
├── dataset/            # Released requests, worked plans, briefs, media, and databases
├── scripts/            # Development transcript and packaging tools
└── README.md
```

</details>

## Design principles

> A reviewer should be able to trace a funded dollar from the booking, through the constraint that allowed it, back to the report the client could see that day.

- **Evidence has a date.** Keep the report ID, reporting window, and settlement state with the metric.
- **Constraints decide what can be bought.** Rank only the options the client can actually authorize.
- **Interpretation has a source.** Attach a copy line, asset, or source-video timestamp to a creative observation.
- **Verification has its own inputs.** Give the evaluator the release data and execution trace so it can reconstruct the decision.

## HackerRank Orchestrate · December 2026

CampaignIQ was built for **Are the Campaigns Working?** The release spans 30 synthetic client campaigns and three objectives: minimize cost per outcome, maximize confirmed outcomes, or maximize net value. [Challenge brief](problem_statement.md)

---

<p align="center"><strong>CampaignIQ</strong><br>Every marketing dollar backed by evidence.</p>
