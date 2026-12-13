# CampaignIQ

`agent.plan_case` retrieves typed campaign evidence, computes the financial metrics, and recommends authorized rollout spend. The CSV includes allocations, unallocated budget, delivery-level metrics, evidence references, and applicable scenarios.

## Setup and offline run

From the repository root with Python 3.11 or newer:

```console
python -m pip install -r code/requirements.txt
python -m unittest discover -s code -p "test_*.py" -v
python code/main.py plan --mode offline --requests dataset/sample_marketing_requests.csv --output .campaigniq-cache/sample-plans.csv --trace code/traces/sample.jsonl
```

Keep development outputs under `.campaigniq-cache/`. Omit `--output` to write CSV to stdout. With `--case-id`, the same command runs one request. The structural evaluator runs from `code/`.

```console
python -m evaluation.main --requests ../dataset/sample_marketing_requests.csv --plans ../.campaigniq-cache/sample-plans.csv
```

The structural evaluator checks the CSV contract, coverage, duplicate placements and budget reconciliation. Run the worked-plan regression from `code/` to compare the same planning API's metric values, funded placements, spend amounts, and unallocated balance.

```console
python -m evaluation.worked_metrics
```

## Financial and performance metrics

`CaseRun.metrics` contains per-delivery calculations and request-level scenarios. Every calculated metric carries source IDs and its calculation inputs. Python uses exact ratios for threshold comparisons and decimal currency for net value. The calculation engine uses the request cutoff and requires comparable, disjoint evidence for pooled results. Pending or undefined values serialize as null. Confirmed measured zeros serialize as numeric zero.

The worked regression checks all 37 cases, 59 funded placements, and 270 listed metric entries. The API also reports the 256 additional client deliveries in ineligible scopes for evidence review. The comparison uses the fields present in the worked metric rows and allows 0.005 USD or 0.005 percentage points for displayed metrics. It compares spend, balances, statuses, limits, flags, and counts exactly. The offline evaluator and tests use the worked answers as fixtures.

Reporting coverage can limit a scenario. A browser-session dashboard supports a conditional sensitivity calculation on its listed candidates. A full-cohort bound requires a validated, finite candidate set. An overdue report without a new settlement date leaves deadline feasibility pending. A signed quote shared by several deliveries needs evidence identifying its historical basis before it can support a per-placement projection.

## Rollout allocation

Each candidate uses the eligible case scope and its own qualifying delivery evidence, secondary limit, and currently effective signed terms. Flexible spending uses integer cents. Local fulfillment units impose a spend cap of `floor(100 × units ÷ expected outcomes per dollar)` cents. For net value, the solver ranks incremental contribution per dollar after incentive and media costs. It requires a positive contribution.

The allocator uses marginal greedy selection for independent scope and placement caps. Shared ad-group caps use exact integer minimum-cost flow, with branching for intersecting groups. It compares whole signed bookings and portfolio combinations at their quoted prices. Equal marginal scores use stable scope and ad IDs. The allocation trace records the source IDs, constraints, inputs, and reasons for each excluded candidate.

An explicit reserve reduces the available rollout budget. A proposed experiment uses the balance after the rollout. Signed image, video, crop, and other creative conditions that the available catalog facts cannot verify leave the placement pending clearance.

## Evidence retrieval

`EvidenceStore.marketing_requests()` reads the request CSV and can filter by case or campaign. `EvidenceStore.for_request(request)` returns a typed `EvidenceBundle`. Use `EvidenceStore.tools_for(request)` for individual scoped SQLite tools. Client scopes and deliveries stay separate from the campaign's mapped peers. The brief, ads, reports, limits, video intervals and complete comparison arms retain their release identifiers. The bundle preserves each member of a multi-delivery arm for later analysis.

Each historical query uses the request's `as_of`, including delivery and publication dates and both dates on ad limits. Report selection keeps one applicable snapshot per delivery and outcome or metric. A known `settles_on` records expected settlement, and a later published value is required to establish confirmation. A review is partial only when the release indicates an incomplete export, the measured window is shorter than the requested window, or the request provides an explicit partial audit handoff. The trace shows which permitted snapshots were visible and which were selected. [Data contract](docs/DATA_CONTRACT.md)

## Gemini opt-in

Configuration comes from the process environment, with the repository-root `.env` as a local fallback. To use a different file, pass `--env-file PATH` before the subcommand. `code/.env.example` contains the supported settings. Set `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) locally to use the Gemini Developer API. Do not include the key in commands, source code or traces.

```console
python code/main.py smoke-gemini
python code/main.py plan --mode gemini --requests dataset/sample_marketing_requests.csv --trace code/traces/sample-gemini.jsonl
```

The first command sends one small structured-generation request with no dataset content. It bypasses caching and retrying. It exits `0` for a validated reply, `2` when a key or call budget is unavailable, and `1` for a failed request or an invalid reply. Gemini mode on `plan` classifies request intent in the trace. Python computes metrics and allocations in either mode. The default is offline. Gemini mode uses the configured Gemini model and falls back locally on errors. Charges, if any, depend on the configured Gemini account and model.

| Setting | Default and behavior |
| --- | --- |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite`. |
| `CAMPAIGNIQ_MODE` | `offline`. Use `gemini` or `--mode gemini` to opt in to the provider. |
| `CAMPAIGNIQ_TIMEOUT_SECONDS` | `20` for each SDK request. |
| `CAMPAIGNIQ_MAX_ATTEMPTS` | `3` per generation, including the original call. |
| `CAMPAIGNIQ_MAX_API_CALLS` | `100` per CLI run, counting retries. Set `0` to allow cache reads without spending calls in Gemini mode with a configured key. |
| `CAMPAIGNIQ_BACKOFF_SECONDS`, `CAMPAIGNIQ_MAX_BACKOFF_SECONDS` | `1` and `16`. A `Retry-After` beyond this bound causes immediate fallback. |
| `CAMPAIGNIQ_CACHE_PATH` | `.campaigniq-cache/responses.sqlite`. Contains only validated structured outputs keyed by model, prompt, schema, and relevant inputs. |

The Gemini usage summary counts actual SDK invocations, validated cache hits, and calls for which usage metadata was returned. Token totals sum observed counts, with `null` for a token field that was never reported. A cache hit does not count as a new API call or inherit historical usage. Keep the cache and generated traces local. [Google Gen AI Python SDK](https://github.com/googleapis/python-genai)
