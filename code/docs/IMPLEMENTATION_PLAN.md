# CampaignIQ implementation plan

CampaignIQ will expose a Python `plan_case` API and a batch CLI through `code/main.py`. Use a single orchestration process, the eight read-only SQLite databases, and the Google Gemini Developer API via the `google-genai` SDK. Default `GEMINI_MODEL` to `gemini-3.5-flash-lite`. Keep credentials in the process environment and identify the SDK version, model, prompt versions and data fingerprint for every run. Runtime dependencies will cover the Python CLI, typed validation, Gemini and the media tooling demonstrated to be necessary in the pilot. There is no OpenAI API dependency, frontend, vector database, or multi-agent framework. Google lists the requested model and documents structured output for its SDK. [Model reference](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) · [Structured output](https://ai.google.dev/gemini-api/docs/structured-output)

## Decision pipeline

| Stage | Responsibilities and handoff |
| --- | --- |
| Load the request | Parse CSV types, read the brief by its declared campaign ID, and attach the cutoff and output requirements to the request context. Keep a stable row order. |
| Retrieve evidence | Parameterized SQLite tools for scopes, deliveries, outcomes, secondary reviews, limits, comparisons and segments. Include rejected and superseded records in the trace with their reason. Derive an allowlist of source IDs for subsequent reasoning. Use targeted retrieval of peer and archive references. |
| Interpret intent and signed terms | Extract obvious constraints in Python, such as literal record IDs, known operators, and simple minimums. Use Gemini with a small structured schema for complex contracts, exceptions and requested deliverables. It returns propositions such as current policy, dated quote and provenance, disputed arm change, or shot requirement. Validate IDs and quoted values against the relevant records and question. A hard constraint with conflicting or missing evidence blocks the affected spend. |
| Inspect creative | Request multimodal analysis only when an actual crop, copy, opening, destination cue, or gallery card affects the task. Resolve media paths locally. Feed the relevant delivered asset or clip and its original time offset. Use ordered stills for galleries and timestamped frames or a local clip for short windows where sampling precision matters. Use video/audio input when timing or sound matters. Record observations and confidence with the exact input and timestamps. [Video understanding](https://ai.google.dev/gemini-api/docs/video-understanding) |
| Compute decisions | Python selects controlling snapshots, computes metrics and status, checks the guardrails, reconstructs comparisons, and solves the allocation. Compute future test feasibility from approved terms in a separate calculation against the leftover. Produce a ledger showing candidate rejection reasons, formulas, caps, and budgets. |
| Generate the plan | Render core facts and numbers from the ledger. Use Gemini for grounded creative concepts and wording within the permitted change. Validate source IDs, scope, comparison status and creative references, and render money and numeric results from Python. If Gemini output is invalid after bounded retries, retain the supported deterministic assessment, record the unresolved observation, and withhold spend that depends on it. |
| Persist and validate | Store one structured trace and plan per case, together with module and prompt versions and model usage. Validate fixed invariants before atomically publishing the generated root CSV. All rows are produced through `plan_case`, including sample mode. |

The deterministic solver supports divisible spend, same-scope and shared capacity constraints, and indivisible booking or bundle choices. Use exact decimal arithmetic for money and threshold decisions, and stable tie-breaking. For simple divisible rollout, maximize eligible outcome efficiency subject to caps and positive support. For net value, prioritize positive incremental contribution per budget dollar. Where groups overlap or a portfolio guardrail couples choices, solve against the complete constraint set rather than applying a candidate-level sort. For small fixed option sets, enumerate feasible combinations and use the requested objective, costs and exact guardrail counts. Keep the observed metrics and forecast units separate. Definitions and formulas are in the [data contract](DATA_CONTRACT.md).

## Independent evaluation

Build the evaluator alongside the deterministic core. Use an independent evidence reader and recalculation path. The evaluator may share format types and source ID parsing with the agent. It should independently query source rows and recompute the constraints from the request and releases, including where the agent omits a relevant request constraint. Validate claim-to-evidence links, interpretation of controlling snapshots, findings, and citations in addition to the CSV.

| Check | Expected evidence |
| --- | --- |
| Coverage and format | Exact CSV header, case ID set and row count, five JSON array columns, valid states and numeric types, no duplicate allocations, one matching trace per case. |
| Time and scope | Submitted sources resolve, belong to the case or an explicitly identified reference, and satisfy delivery and report availability. Scope, campaign, language and approval are correct for a funded placement. |
| Arithmetic and authorization | Recompute outcomes and spend, guardrail numerators and denominators, risk bounds, signed quote values, caps, bundle conflicts, and budget balance. Check the selected candidate against feasible alternatives. |
| Experiment claims | Rebuild all reported arm members. Verify controls, attribution limits, pooled count eligibility, settled states, and the result that changes the decision. Recompute both-arm costs, sample size, start and settled-readout feasibility where specified. |
| Creative grounding | Verify that cited media was served, that timestamps are inside the relevant window, and that the recommended change respects the signed clearance. Use a focused, independent visual spot check when a deterministic verification cannot establish the claim. Record this evidence and any unresolved issues. |

Report a verdict and reason for each of 500 scored cases in `evaluation/evaluation.md`, with IDs of the evidence and trace steps that support the verdict. Evaluate the exact traces and CSV staged for submission. Use the 37 worked samples as regressions for mechanics and argument quality. Use scored contrast pairs to check whether changes in a cap, deadline, approval, assignment audit, count or guardrail produce the expected change in behavior. Derive those pairs from shared wording and evidence variations, without routing by known case IDs. Make the evaluator's limitations visible in its verdicts and report.

## Sequence for the 24-hour build

| Elapsed | Deliverable and exit condition |
| --- | --- |
| 0–2 h | Implement typed inputs, read-only ingestion and a thin public API. Verify exact joins and temporal snapshot selection. Run one authenticated text and one timestamped multimodal request to verify the pinned SDK, credentials, model access, response schema, and usage reporting. |
| 2–7 h | Implement and independently verify deterministic status, efficiency, caps, finance, fixed booking and audit logic. Run the 37 samples through the real API entry point as soon as the output writer is usable. Check all budgets, candidate reason codes, and explicit sample calculations. |
| 7–12 h | Implement request constraint extraction, assignment reconciliation, media inspection and follow-up feasibility. Prioritize placement clearance, arm pooling, first-attempt audit semantics, and priced or deadline-bound trials. Run a small scored pilot across the taxonomy and review traces for evidence gaps. |
| 12–18 h | Run the 500-case batch with bounded concurrency, checkpoints and reliable retries. Evaluate continuously. Fix general rules when a contrast pair or evaluator check fails. Recompute affected cases through the API and run a final coherent evaluation against the published CSV. |
| 18–24 h | Reserve time for representative manual review, final evaluator and usage reports, clean packaging, extraction verification, and transcript export after the coding session closes. Use the pinned environment and document the exact full-run command. |

## Runtime and reproducibility

- Cache intent extraction by exact request text, schema and prompt/model version where the extracted rules are question-only. Cache grounded decisions only with the full relevant request, cutoff, and evidence fingerprint. Cache creative observations by asset content hash, clip/crop bounds, modality settings, and prompt/model version. Two similar questions or shared master files can legitimately require different answers or observations.
- Use checkpointed writes with stable case order, bounded retry/backoff for transient errors, and a fixed policy for model or asset failures. Distinguish retries, cache hits, calls that returned usage, and calls with unavailable usage. Leave `output.csv` publishing to a validated completed run. A saved evidence replay can verify original outputs, while a fresh Gemini run may vary on semantic judgments.
- Measure pilot token use and throughput before setting full-run concurrency. Record provider/model, call count, input and output token counts, any cached and thinking tokens reported, provider-tier rates, estimated cost, totals and per-request averages for the run that generated the submitted CSV. Record whether prior cached responses were reused and how their usage was attributed. Use the account's actual rate limit and the applicable pricing at run time. [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)

## Submission verification

The phase verified the published schema against `dataset/output.csv`, the 37 worked outputs, and the input case sets. The four starter files under `code/` are zero-byte placeholders. The application, scored output, reports, and final archives are later deliverables.

| Root artifact | Required contents and check |
| --- | --- |
| `output.csv` | Generated by the implemented batch API with 500 scored case rows and the exact published header. Verify CSV parsing, JSON types, eligibility, metrics, and budget reconciliation. Fix generation and rerun when it fails. |
| `code.zip` | At its root, runnable solution, dependency declarations, prompts, configuration templates, and solution README with setup and reproduction commands. Include scored agent traces and `evaluation/evaluation.md` and `evaluation/usage_report.md`. Verify a fresh staging ZIP by listing and clean extraction. Exclude dataset, generated submissions, private configuration, local environments, caches, and embedded archives. |
| `chat_transcript.zip` | Exactly `log.txt` and `agent-trace.zip` at the archive root. The inner ZIP holds manually reviewed coding-agent sessions under `agent-trace/<tool>/`. Export after closure with the existing scripts. Leave scored application traces in `code.zip`. |

## Open decisions before the scored run

- **Forecast assumptions.** Where the request does not prescribe a forecast, pilot a conservative conversion from mature historical yield to current capacity. State the assumption, cap it by signed inventory and keep confirmed historical counts separate from forecasts. Do not infer strong confidence from small settled counts.
- **Evidence authority.** Dated terms can appear in the request, `ad_limits.reason`, `measurement_definition`, or A/B assignment notes. Implement visible source-class precedence where stated. Preserve unresolved conflicts and cite the specific missing approval rather than substituting a benchmark or later report.
- **Media precision.** Crop and playback rules are encoded in prose and segment ranges. Check the exact delivered variant, and use timestamps only when justified by that media and the available segment evidence. The pilot must test short overlays, text language, audio and sequential gallery cards separately.
- **Operational readiness.** The model ID is documented. This phase did not make an authenticated Gemini call or measure quota, latency or token counts. Validate those early to protect the 500-case run window. The open Codex session remains pending export after closure.
