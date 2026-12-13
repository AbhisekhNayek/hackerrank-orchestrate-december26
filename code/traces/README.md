# Run traces

Planning writes a local JSONL trace by default. Use `--trace` to choose its path. Each case records its request cutoff, client and peer delivery IDs, retrieval tools, tool parameters, retrieved source IDs, selected snapshot IDs, and the filters applied during retrieval. `report_states` records the selected source, publication date, expected settlement date and maturity for each requested metric. Retrieval uses local SQLite and release files in either mode. Generated trace files are ignored by Git.

`decision_metrics` records the delivery calculations. `case_calculations` records pooled observations, comparison-arm metrics, and conditional forecasts or deadline checks where supported. Both include source IDs and calculation inputs.

`allocation_solver` identifies the optimization method. `allocation_candidates` records each placement's evidence sources, binding limits, exclusion codes, and final spend in cents. `booking_options` records signed portfolio alternatives and the checks applied to each.

`creative` includes catalog copy, CTA and language cues, inspected or unavailable media, source hashes, media paths, video windows, extracted timecodes, and linked recommendations.

`intent_spec` records the locally validated request requirements. `comparisons` records completed arm membership, delivery-level and pooled readouts, attribution conclusions, and proposed test feasibility.

`validation` lists the source IDs verified against retrieved evidence. `final_plan` contains the values exported to the CSV. Each case includes its model usage and a `resumed` flag. The final run row shows the input and planner fingerprints, aggregate token and call counts, cache hits, failures, and any dispatch reservations without a completed case record. Missing observed token usage is null.
