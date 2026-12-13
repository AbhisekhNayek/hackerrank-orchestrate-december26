# CampaignIQ

`agent.plan_case` retrieves typed campaign evidence, computes the financial metrics, and recommends authorized rollout spend. The CSV includes allocations, unallocated budget, delivery-level metrics, evidence references, and applicable scenarios.

## Setup and offline run

From the repository root with Python 3.11 or newer:

```console
python -m pip install -r code/requirements.txt
python -m unittest discover -s code -p "test_*.py" -v
python code/main.py
python code/main.py --sample
python code/main.py --case-id case_01
python code/main.py --offline
```

The default run writes all scored requests to root `output.csv` and records the trace at `code/traces/scored.jsonl`. Sample and single-case CSVs go under `.campaigniq-cache/`. Case lookup checks the scored requests, then the sample requests when no alternate input was selected. Use `--requests`, `--output`, or `--trace` to override the files. Use `--stdout` to stream CSV. `--offline` forces local planning even with Gemini configured.

Each validated case is saved in `.campaigniq-cache/planning.sqlite`. Rerun the same command after an interruption. The checkpoint verifies the request contents, evidence files, planner code, and run settings before reusing a result. A local-only run also checks the creative response cache for changes. Use `--checkpoint` with a different SQLite filename for a fresh batch. CSV and JSONL files are each published after the full request set validates.

Run the independent evaluator from `code/` after generating the scored and sample artifacts.

```console
python -m evaluation.main
python -m evaluation.main --sample
```

The evaluator reads the original release and audits the output CSV against its execution trace. The scored run writes `code/evaluation/evaluation.md` and `code/evaluation/usage_report.md`. Sample reports go under `.campaigniq-cache/`. A failed check returns a nonzero exit code. The reports distinguish deterministic failures from cases that need human review for missing or ambiguous evidence. Use `--contract-only` for CSV-only validation or `--code-zip ../code.zip` to also inspect an assembled code archive.

Run the worked-plan regression from `code/` to compare the planning API against the published samples.

```console
python -m evaluation.worked_metrics
```

## Financial and performance metrics

`CaseRun.metrics` contains per-delivery calculations and request-level scenarios. Every calculated metric carries source IDs and its calculation inputs. Python uses exact ratios for threshold comparisons and decimal currency for net value. The calculation engine uses the request cutoff and requires comparable, disjoint evidence for pooled results. Pending or undefined values serialize as null. Confirmed measured zeros serialize as numeric zero.

The worked regression checks all 37 cases, 59 funded placements, and 270 listed metric entries. The API also reports the 256 additional client deliveries in ineligible scopes for evidence review. The comparison uses the fields present in the worked metric rows and allows 0.005 USD or 0.005 percentage points for displayed metrics. It compares spend, balances, statuses, limits, flags, and counts exactly. Worked answers are used only for development regression checks.

## Comparison analysis and test design

The planner shows each completed arm's assigned deliveries, historical spend, qualifying outcomes, and secondary counts or pending status. It pools deliveries when the assignment notes and cohort settings support a combined readout. The finding describes the compared creative, the recorded design limitations, and how today's guardrails and clearances affect the booking. Matched language tests show both the actual caption language and the audience setting.

A proposed experiment specifies one change, a control, fixed conditions, and a rule based on both settled metrics. Priced proposals use the balance after rollout. The feasibility note covers any funding gap, approved distinct roster requirement, and timing constraint. For multiple signed slots, the planner chooses the largest feasible sample and records why other slots miss the requirements.

`IntentSpec` records request requirements from local parsing. Optional Gemini interpretation uses `--intent-calls`, shares the configured Gemini pace and input allowance, and accepts only an exact excerpt from the question. Numerical results, pricing, and authorization come from Python and the cutoff-visible records.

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

The first command sends one small structured-generation request with no dataset content. It bypasses caching and retrying. It exits `0` for a validated reply, `2` when a key or call budget is unavailable, and `1` for a failed request or an invalid reply. Python computes metrics and allocations in either mode. The default is offline.

## Creative inspection

The CLI selects media for requests about creative changes, served assets, or a linked peer. It reads the actual ad caption and CTA. FFmpeg extracts images, crops, frames, and relevant audio in memory. Video observations use actual source frame timestamps and the delivery's recorded playback windows where available. Galleries retain their card order. A missing model result or unextractable interval is marked in the trace.

```console
python code/main.py smoke-media
python code/main.py plan --mode offline --prepare-media --requests dataset/sample_marketing_requests.csv --trace code/traces/creative-samples.jsonl
```

`smoke-media` makes at most one image analysis request. Offline preparation checks input bytes and sample extraction. For live analysis, set `--mode gemini` and supply `--creative-calls`, `--creative-rpm` and `--creative-input-tokens` using the active project limits and remaining budget. Keep the run's input allowance within the project's available per-minute quota. The allowance is a conservative estimate. Actual token counts come from successful SDK responses. The CLI bounds each batch, paces calls, stops on quota exhaustion, and can reuse validated local observations without a key. [Google AI Studio quota guidance](https://ai.google.dev/gemini-api/docs/rate-limits)

Observation cache keys include the source asset hash, model, prompt and schema versions, crop and extraction profile. Each trace maps cached findings back to the current ad, card, delivery, path, and, for video, the source timestamp. Proposed edits cite a catalog line or an observed sample. Engagement can motivate a test whose decision uses the qualifying outcome and secondary metric. Peer evidence supplies inspiration. Creative observations can inform review of signed placement conditions. The allocator still requires verified clearance for authorization.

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
