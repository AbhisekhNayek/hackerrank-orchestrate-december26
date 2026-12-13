# Run traces

Use the CLI's `--trace` option to create a local JSONL file here. Each case records its request cutoff, client and peer delivery IDs, retrieval tools, tool parameters, retrieved source IDs, selected snapshot IDs, and the filters applied during retrieval. `report_states` records the selected source, publication date, expected settlement date and maturity for each requested metric. A Gemini run also records its structured intent status and observed usage. Retrieval uses local SQLite and release files in either mode. Generated trace files are ignored by Git.

`decision_metrics` records the delivery calculations. `case_calculations` records pooled observations, comparison-arm metrics, and conditional forecasts or deadline checks where supported. Both include source IDs and calculation inputs.

`allocation_solver` identifies the optimization method. `allocation_candidates` records each placement's evidence sources, binding limits, exclusion codes, and final spend in cents. `booking_options` records signed portfolio alternatives and the checks applied to each.

`creative` includes catalog copy, CTA and language cues, inspected or unavailable media, source hashes, media paths, video windows, extracted timecodes, and linked recommendations. Gemini or local media preparation runs include an aggregate usage line for SDK calls, reported token usage, provider and observation cache hits, and failure counts.

`intent_spec` records the locally validated request requirements. `comparisons` records completed arm membership, delivery-level and pooled readouts, attribution conclusions, and proposed test feasibility.
