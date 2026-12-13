# CampaignIQ data contract

[Problem statement](../../problem_statement.md) · [JSON field guide](../../dataset/output_json.md) · [Submission requirements](../../SUBMISSION.md)

## Release inventory and decision grain

The release contains 500 scored requests and 37 disjoint sample requests across 30 campaigns. The 37 worked plans join one-to-one with the sample requests. Each request is an independent decision with its own budget and cutoff. `campaign_id` finds the shared brief through its declared Campaign ID. `case_id` selects the decision's scope set. Geographies and ad IDs can recur across cases with different audiences, outcomes, caps, and approvals.

The scored and sample request files share these columns.

```text
case_id,campaign_id,question,as_of,decision_deadline,budget_usd,objective,success_event,outcome_value_usd,incentive_cost_usd,secondary_metric,secondary_operator,secondary_limit_pct
```

Use the row's goal, qualifying event, remaining budget, secondary operator and limit. The brief supplies outcome semantics, attribution, product and audience context, and campaign-wide budget and testing allowance. The campaign total does not add money to the request. Interpret dated quotes, signed terms, and any additional constraints in the question and evidence. Currency blanks are absent inputs. In particular, `outcome_value_usd` is blank for 16 scored net-value requests that supply signed terms elsewhere.

All eight SQLite files passed `PRAGMA quick_check`. The release defines one table per database with cross-file logical joins.

| Database and table | Rows | Grain, join key, and payload |
| --- | ---: | --- |
| `case_scopes` | 1,239 | `scope_id` PK, nullable `case_id`. `country`, `region`, `audience`, `platform`, `channel`, `device`, `os`, `language`, `age_band`, `eligible`, `max_spend_usd`. |
| `delivery_report` | 2,155 | `delivery_id` PK, `scope_id`, `ad_id`, `delivery_date`, `impressions`, `clicks`, nullable `interactions` and `video_starts`, `spend_usd`. Every delivery resolves to exactly one scope and ad. |
| `ads` | 221 | `ad_id` PK, `campaign_id`, `ad_copy`, `cta`, `media_path`, `ad_source`, `brand`. 207 campaign ads and 14 peer ads. |
| `outcome_reports` | 4,571 | `report_id` PK, `delivery_id`, `event`, `stage`, nullable `count`, `reported_on`, `settles_on`, `measurement_definition`. Unique by delivery, event, publication date. |
| `secondary_reports` | 2,193 | `report_id` PK, `delivery_id`, `metric`, nullable `numerator` and `denominator`, `window_days`, `reported_on`, `settles_on`. Unique by delivery, metric, publication date. |
| `ad_limits` | 792 | `limit_id` PK, `scope_id`, `ad_id`, nullable `max_spend_usd` and `remaining_capacity`, `effective_on`, `reported_on`, `reason`. `reason` carries signed clearances, quotes, finance terms, and experiment logistics. |
| `ab_tests` | 210 | Membership key `(comparison_id, arm_id, delivery_id)`. `assignment_method`, `changed_element`, `held_fixed`, `reported_on` are member-level evidence. 98 comparisons, with two deliveries in 14 arms. Arm IDs repeat across comparisons. |
| `video_segment_metrics` | 594 | `segment_report_id` PK, `delivery_id`, `segment_start_ms`, `segment_end_ms`, `playbacks_at_start`, `playbacks_at_end`, nullable `cta_clicks`, `reported_on`. Ranges refer to the linked original video. |

The 30 briefs cover these different units of credit among others. Starbucks requires a first install within 24 hours of the click and a first paid order within 48 hours of installation, fulfilled by a participating store. AT&T credits one household after four lines and required ports within seven days. Postman requires the advertised PDF to be delivered within 48 hours, with the first qualifying download counted once. Target counts retained units from order lines. Fanout counts one workspace after publication on both assigned channels. Installs, QR scans, draft starts and video engagement help explain the funnel.

## Retrieval and evidence precedence

1. Open the kickoff databases read-only. Retrieve all scopes for the case, including disallowed scopes for explanation. Join deliveries on `scope_id` and the catalog on `ad_id`. Fetch histories by `delivery_id`. Select base delivery rows before joining one-to-many histories to avoid multiplying dollars or outcomes.
2. Use `delivery_date <= as_of` and `reported_on <= as_of` for delivery-associated facts. Apply both `reported_on <= as_of` and `effective_on <= as_of` to current limits and any similarly dated terms. `decision_deadline` is a planning horizon. Across the scored requests it falls two to four calendar days after `as_of`. A pending record's `settles_on` can support a revisit plan if it fits the deadline. The existence of that date does not establish the settled value.
3. Normally choose the latest published snapshot for the exact field on that delivery. Use the request's specified source class before recency when instructed. The IKEA signed seven-day household reconciliation controls the qualifying count, and later operational dashboard rows are context. GitHub's practice-organization audit explicitly requires the latest published snapshot even if its numerator is pending. A revision replaces the earlier count, including downward corrections. Never sum versions of one record or fall back to a stale pass when a controlling published snapshot is pending.
4. Require `stage='outcome'`, the row's exact `success_event`, and an applicable `measurement_definition` for qualifying counts. Compare spend and counts from the same inclusive delivery cohort. Use exact `secondary_metric` and compatible window and denominator semantics. Keep source IDs for the selected and materially rejected records. For repeated `(scope_id, ad_id)` deliveries, keep the delivery-level facts through reconciliation. Pool only when cohort equivalence and disjoint credit are supported.
5. Allow new spend only for a client ad of the request's campaign in a case scope with `eligible=1`, positive remaining room, established guardrails, and any signed creative or booking requirements satisfied. A matching city string does not establish audience eligibility. Peer scopes have null `case_id` and eligibility. Retrieve explicit external reference deliveries independently for benchmark analysis and keep their metrics out of allocation calculations.

### Measurement states

| Status | Meaning and representation |
| --- | --- |
| `confirmed` | Settled, compatible evidence. Use numerical `0` for a measured zero count or rate with a positive denominator. |
| `pending` | A cutoff-visible record has an unresolved expected value. Preserve `null` and the review date where supported. |
| `unavailable` | No usable record, denominator is zero, or a value is undefined. A confirmed zero qualifying count still makes cost per outcome undefined. |
| `partial_window` | Evidence covers only a portion of the required window. Report its coverage and use bounds for authorization only where the request supplies a fixed denominator and bounded missing observations. |
| `projected` | A modeled booking or forecast. Preserve the assumptions and separate it from historical observations. |

Secondary `meets_limit` is `true` or `false` only when settled evidence or an explicitly allowed bound establishes the result. Otherwise use `null`. Use exact counts or decimal values for eligibility and round only for display. A floor or ceiling is inclusive for `>=` or `<=`.

## Budget, capacity, and calculations

- **Observed efficiency.** `S` is eligible historical media spend, `Q` is the count of settled qualifying outcomes in that cohort, `n` is the audited numerator, and `D` is its review denominator. Cost per outcome is `S / Q` when `Q > 0`. Outcomes per $100 is `100 * Q / S` when `S > 0`. Funnel conversion uses `100 * Q / comparable_starts`. Pool compatible rates as `100 * sum(n) / sum(D)` and efficiency as `sum(S) / sum(Q)`. Compare the direction and unit explicitly. An exact ceiling has at most `floor(D * L / 100)` violations. An exact floor requires at least `ceil(D * L / 100)` successes. Keep the denominator fixed for one-event stress tests.
- **Ordinary rollout.** Respect `sum(x) <= budget_usd`, each scope cap across all funded ads in that scope, and each applicable ad-by-scope cap across all lot lines for that pair. `max_spend_usd=0` is a closure. A null money cap provides no cap from that row. Use the latest currently applicable signed limit, keeping the record ID and both dates. Positive `remaining_capacity` is in qualifying units. Respect it independently of USD caps and document the forecast assumption when converting using mature outcomes per dollar. Zero unit capacity closes the placement. Never transfer local stock or appointment limits. Apply a signed group cap to the combined named variants, even across the markets listed in the request, and count it once. Do not subtract historical media from a forward-looking cap. Any unspent or unsupported dollars remain unallocated.
- **Minimum evidence and approval.** Apply a requested minimum of confirmed outcomes at the stipulated cohort grain. Resolve extra audit floors on their own denominators. Poster-source audit uses all attributed audited QR entries, guide-fit audit uses successful PDF deliveries, demo-fit audit uses all bookings, and practice-organization audit uses first workflow starts. Stripe first-attempt routing and zero live-mode misroutes are independent. A corrected retry can qualify for the primary metric without passing the first-attempt check.
- **Bounded audits.** For the explicitly fixed cohort, use rate bounds `100 * observed_violations / D` through `100 * (observed_violations + unresolved) / D` when each unresolved record can contribute at most one. The additional violations allowed by an upper limit are `floor(D * L / 100) - observed_violations`. Preserve the unresolved count and distinguish that headroom from the number still unresolved. At a 2% cap on 100 records, bounds of 0–2% establish a pass and bounds of 1–3% do not establish approval under the requested worst-case rule.
- **Fixed bookings and value.** An indivisible quote gives a price for the full block. When the request requires it, compute projected units as `floor(price * Q / S)` using the paired historical delivery. Use settled historical secondary rates for the quoted candidate where stipulated. For explicitly signed forecast counts, use those counts directly. Enumerate mutually exclusive choices and caps and score projected totals. A bundle can overlap the two standalones. Apply an account-wide forecast rate to summed numerators and denominators and enforce any separate per-market cap when present. For a quoted net-value block use `projected_Q * (unit_contribution - per_outcome_incentive) - price` with pre-incentive contribution. Signed contribution already net of incentives uses `projected_Q * effective_unit_contribution - price`. Use the dated, ad-specific terms once. For historical net value use the observed count and historical spend, and divide by that spend when ranking net contribution per observed dollar. Leave full-budget alternatives unused when the request requires a positive contribution and none qualifies.
- **Future test.** `unallocated_budget_usd = budget_usd - sum(rollout allocation_usd)` regardless of any proposed test. Test cost is both media arms plus one-time fees, unless the quote already supplies a total. Validate approved unique users per arm across the slot. With concurrent arms and daily delivery rates, compute the maximum full delivery days across the arms using ceilings. Add those days and the full review lag to the authorized start date, using day zero when the quote specifies it. Price, roster, start clearance and settled readout are separate constraints. Choose the largest feasible mutually exclusive slot when requested. Do not turn an unapproved experiment into booked spend.

## Comparisons and creative evidence

- Retrieve both assigned arms of a visible relevant comparison and retain delivery membership. Verify actual copy, media, clip, CTA, language, population, dates, placement, offer, and destination against the nominal treatment. Give one element causal credit only when assignment, independent subjects, comparable windows, and controls support that inference. A valid test changing several elements can support the delivered package. Report later additions, repeats, self-selection, changed windows, immature reviews, and any cross-arm identity overlap explicitly. Pool multi-delivery arms only when disjoint eligible subjects and consistent measurement are established. A clean comparison and present-day release clearance answer different decisions.
- Resolve `media_path` relative to `dataset/`. Split on line breaks so gallery cards retain their order. Empty paths can represent copy-only ads. All 88 referenced files resolve locally, including 60 JPEGs and 28 MP4s. Assets may be reused by different ads with different copy or playback ranges. A preview image or full master can inform production, while the delivered file, rendered crop, or verified playback range establishes what viewers saw. Compare text language to the scope language in language tests. Cite creative observations precisely by ad/media, gallery card or crop, and original-video timestamp or playback bounds as relevant.
- Segment retention uses `playbacks_at_end / playbacks_at_start`. A CTA comparison per 100 uses `100 * cta_clicks / playbacks_at_start` for that segment. Use the segment record as engagement evidence and the qualifying outcome and secondary reports to make the rollout or switch decision.
- Compare a cited archive or peer delivery only at the same metric definition, window, product/goal, attribution, audience and comparable placement. Separate an engagement reference from an outcome benchmark. An idea borrowed from a peer becomes a testable hypothesis on the client's creative, supported by the exact source detail. For a new creative give an image or scene, usable copy and CTA, and the client evidence and peer inspiration where requested.

## Output contract

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

`dataset/output.csv` has this exact header and no data rows. Write the generated root-level `output.csv` as UTF-8 and LF with exactly one row for every scored case. Preserve CSV quoting with the standard writer and write compact, single-line JSON with strict JSON numbers and boolean values. Each of the five `_json` columns is an array of objects. Use `[]` for empty arrays and include at least a specific rationale when spend is withheld.

| Field | Required structure and checks |
| --- | --- |
| `allocations_json` | Each funded object includes `ad_variant_id`, `scope: {"scope_id": ...}`, and numeric `allocation_usd`. Reconcile duplicates and caps by ad and scope. |
| `decision_metrics_json` | `ad_variant_id`, `scope`, `primary` and `secondary` each with `name`, `value`, `unit`, `status`. Secondary also has `operator`, `limit`, `meets_limit`. Include observed spend and count, secondary numerator and denominator, and forecasts or uncertainty where needed to verify the decision. Include material alternatives. |
| `creative_recommendations_json` | `ad_variant_id` (can be null for a new concept), `element`, `proposed_change`, and `reference` for a concrete line, image cue, or timestamp. Cite its source in `evidence_refs_json`. |
| `comparisons_json` | `status`, `comparison_id`, `arms`, `varied`, `held_fixed`. The last three are lists of strings. `analyzed` uses actual comparison and arm IDs and `finding` with both arm results, guardrail states, and outcome implications. `proposed` uses null comparison ID, short arm names and `decision_rule`. Where quoted, include `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, and `fits_deadline` if a result deadline is given. |
| `evidence_refs_json` | `source_id`, `detail`. Prefer supplied scope, delivery, report, ad, ad-limit, comparison and segment IDs. Point to the request ID for terms supplied only in the question. Each detail states which conclusion the record supports. |
| `unallocated_budget_usd`, `rationale` | Reconcile the numeric balance to booked rollout. Explain the chosen scope and financial tradeoff, unsupported spend, and what evidence or approval could change the decision. |

The worked plans demonstrate useful optional fields. The JSON guide controls the minimum. Base the full-run checks on the published contract, available evidence, and the request's constraints. The artifact layout and independent evaluator checks are in the [implementation plan](IMPLEMENTATION_PLAN.md).
