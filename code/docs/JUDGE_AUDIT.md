# CampaignIQ judge audit

The fresh offline scored run changed 171 of 500 plans. All 500 retained their previous rollout allocations and unallocated balances. The largest remaining risk is creative placement authorization. Of 64 requests in that category, the agent withheld the entire rollout in 61. Some holds may be warranted by the underlying metrics or capacity. The available inspection records do not establish how many could safely be funded.

## Worked evidence and measured changes

The baseline was the exported CSV from the previous independent evaluation. The revised CSV was generated through the planning API. Both used the same 131 release files. The development comparison matched by case ID and ad/scope pair. Reference coverage below counts distinct worked IDs within each case. It measures citation coverage, not the accuracy of every associated claim.

| Measurement | Before | After |
| --- | ---: | ---: |
| Worked allocation and balance matches | 37/37 | 37/37 |
| Matched funded placements | 59/59 | 59/59 |
| Matched published decision-metric entries | 270/270 | 270/270 |
| Checked comparison identities, arms and published feasibility fields | 9/9 | 9/9 |
| Worked source IDs also cited in generated plans | 749/752 | 752/752 |
| Cases covering every worked source ID | 35/37 | 37/37 |
| Worked cases requesting a creative recommendation with a populated recommendation | 4/7 | 7/7 |
| Scored named extracts identified in the rationale | 0/57 | 57/57 |
| Scored deck requests explaining the deck attribution | 0/34 | 34/34 |
| Scored explicit funnel-disagreement questions reporting funnel counts in the rationale | 0/12 | 12/12 |
| Scored internal PASS / REVIEW / FAIL | 423 / 77 / 0 | 423 / 77 / 0 |
| Sample internal PASS / REVIEW / FAIL | 35 / 2 / 0 | 35 / 2 / 0 |
| Unit tests passing | 101 | 108 |
| Scored Gemini API calls | 0 | 0 |

The numeric sample comparison covers primary and secondary values, statuses and limit flags as published. The independent evaluator also reconstructs the applicable scope, ad caps, delivery spend, outcomes and secondary counts. It checks the additional 256 ineligible delivery metrics generated beyond the worked rows. The two completed sample findings agree on Boston's 6 versus 9 USD cost per order and the video guardrail failure, and on the Los Angeles 18 versus 12 pickups with a joint flavor and framing change. The seven proposed tests match the available published feasibility fields, including the two priced Copilot proposals with opposite affordability results. The sample regression does not grade free-text equivalence.

Three missing copy recommendations now carry the actual control ad, its catalog sentence, the proposed treatment and its switch rule. The peer-offer example now identifies the requested offer and cites a delivery of the matching creative. The Starbucks examples use the recorded segment boundaries and clicks per playback start to propose an inspection and test. Their worked plans also describe the shot itself, which the offline run cannot independently substantiate. Additional costs, pooled rates, thresholds and bounds are often present as structured metrics while the rationale omits the requested counterfactual or makes the reader find the relevant number.

## Coverage by primary reasoning capability

Categories use the released-question classification in CASE_TAXONOMY.md. Changed counts compare entire exported rows. REVIEW counts are independent evaluator verdicts.

| Capability | Requests | Changed | REVIEW | Judge finding |
| --- | ---: | ---: | ---: | --- |
| Scope reconciliation | 78 | 78 | 0 | All 34 deck requests now reconcile the planning credit with actual delivery and qualifying snapshots. The other 44 now identify varying scope dimensions, eligibility and observed efficiency. Descriptive differences do not establish a causal targeting effect. |
| Creative placement compliance | 64 | 21 | 63 | Copy and CTA can establish some written conditions. The allocation step runs before creative inspection, so even a later useful observation cannot by itself clear a withheld placement. |
| Completed comparison and attribution | 62 | 0 | 9 | Both arms, count-weighted rates, design changes and assignment limitations are checked. Unclear roster overlap or a multi-delivery forecast still requires judgment. |
| Peer and archive benchmarking | 58 | 58 | 1 | For 57 named extracts the planner now presents both measurements, their dates, the denominator, and reasons for or against comparability. Partial landing-page reports use sessions. The remaining request asks for a new creative brief. |
| Shared or remaining capacity | 52 | 2 | 0 | Per-ad/scope capacity, shared dated caps and group consumption passed the independent checks. Optimality for arbitrary overlapping constraints is not independently certified for every case. |
| Rollout and test design | 50 | 0 | 2 | Settled zero, pending and missing outcomes have distinct behavior. Some treatments still describe an instruction or opening in broad terms. |
| Funnel and qualified efficiency | 48 | 12 | 0 | The explicit discrepancy requests now pair funnel activity with the matching delivery's qualifying result. Reporting the two counts does not establish why users dropped out. |
| Minimum sample and cutoff | 40 | 0 | 0 | The confirmed-count floor and named settlement dates constrain rollout. Retrieval now reports a published non-null count with a future settlement date as pending. |
| Signed unit economics | 16 | 0 | 0 | Audited request-specific contribution, incentive deductions, signed dates and whole-unit bookings. A novel wording of signed terms can still defeat the parser. |
| Audits and bounded guardrails | 14 | 0 | 0 | The fixed-denominator bounds and unrounded limit tests passed. A provisional browser-session count supports only a conditional upper bound. |
| Fixed volume selection | 12 | 0 | 0 | Indivisible bookings and account or per-market limits are independently checked. The two signed portfolio cases enumerate the published alternatives. |
| Test budgets and readout dates | 6 | 0 | 2 | Both arms and setup fees are checked against rollout residuals. Timing involves the distinct roster, concurrent delivery and the reporting lag. |

## Temporal, financial and evidence checks

- The release contains 53 scored cases with a future qualifying report and 11 with a future secondary report in an eligible scope. There are 84 with multiple visible primary snapshots. The evaluator reconstructs the selected snapshot before counting. No scored arithmetic or temporal failure surfaced. The new maturity regression also exercises non-null previews, confirmed zero and the settlement date boundary.
- The 142 scored cases containing future ad-limit rows require both publication and effective dates. The allocator charges shared scope limits collectively and converts qualifying-unit capacity to a spend limit. The independent checks found no overspend or unsupported negative-value booking.
- The agent now distinguishes outbound clicks per impression, interactions per impression, and engaged sessions per landing session. It identifies mismatches in audience, window length, partial exports and pooled placements. These rates supply descriptive context. Confirmed client outcomes still determine rollout.
- The evaluator cannot establish every visual claim, causal paraphrase, or commercially optimal creative choice. More complete narratives can improve usefulness while leaving its verdict unchanged. No official score was available.

## Reproduction

Run the offline sample and scored planner from the repository root. From the code directory run `python -m evaluation.worked_metrics`, `python -m evaluation.main --sample` and `python -m evaluation.main`. Run `python -m unittest discover -s code -p "test_*.py"` from the root. The scored evaluation and usage reports contain the output and trace hashes.
