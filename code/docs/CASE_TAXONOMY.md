# CampaignIQ case taxonomy

The 500 scored cases span 329 distinct question texts. Exactly 171 texts each occur twice and 158 occur once. Repeated prompts were counted per row because a different cutoff, audit, allocation cap, or assigned cohort can change the answer. The primary categories capture the reasoning task that most affects the decision. Every case also needs cutoff-aware retrieval, proof of eligibility, a reconciled budget, and grounded citations. The [data contract](DATA_CONTRACT.md) defines the corresponding evidence rules.

## Scored request categories

| Primary capability | Rows | Distinct texts | What the evaluator should probe |
| --- | ---: | ---: | --- |
| Scope reconciliation | 78 | 39 | 44 ask which delivery breakdown supports spend and 34 ask for reconciliation with a planning deck. Follow the delivered ad identity through the matching cohort and explain any erroneous credit. Use approved markets with usable evidence and room. |
| Creative placement compliance | 64 | 49 | Apply the signed artwork, crop, product, language, CTA, destination, or playback condition to the actual delivered variant. Some pairs have opposite clearances for the same master. A cohort may pass the metric and fail the creative requirement, or the cleared asset may fail the metric. |
| Completed comparison and attribution | 62 | 32 | Reconstruct both historical arms and assignments, including reports pending at cutoff. Distinguish an isolated line edit from multiple changes, selective audience replenishment, time blocks, or duplicate subjects. Compare the arm finding to current authorization. |
| Peer and archive benchmarking | 58 | 58 | 38 cite past campaign extracts, 19 ask about peer engagement references, and one asks for a new Renault still grounded in a peer asset. Explain metric, audience, and window compatibility. Keep the peer's outcome rate out of client spend and build a specific creative idea when requested. |
| Shared or remaining capacity | 52 | 35 | 34 ask about currently usable inventory and 18 add a shared cap over named ad variants. Use the current signed terms, apply stacked caps, and handle future reopenings and zero units without borrowing inventory across placements. |
| Rollout and test design | 50 | 25 | Fund the supported rollout, define a controlled test with a dual-metric switch rule, and keep proposals separate from spend. In 20 cases a follow-up is authorized only for a settled zero count. |
| Funnel and qualified efficiency | 48 | 24 | Reconcile upper-funnel activity to the exact success event, same-cohort spend and limited secondary metric. Explain why a funnel or raw-volume leader may fall behind. |
| Minimum sample and cutoff | 40 | 20 | Apply the stated confirmed-count floor, distinguish pending from low confirmed evidence, and cite settlement timing if a follow-up could change the booking. |
| Signed unit economics | 16 | 16 | Six use dated contribution terms already net of offer credits. Ten use full-budget reservations with pre-incentive contribution and an explicit incentive. Use the right cost base, whole-unit projection where specified, and positivity test. |
| Audits and bounded guardrails | 14 | 13 | Signed seven-day reconciliation, audited cohort denominators, latest published pending audit, dual routing checks, and a fixed denominator with bounded unresolved records. |
| Fixed volume selection | 12 | 12 | Ten choose at most one complete quote using projected whole units. Two enumerate a bundle vs standalone choices using fixed counts and a pooled uninstall cap, with an extra market cap in one question. |
| Test budgets and readout dates | 6 | 6 | Book the supported rollout, then price both arms and setup. Check eligible users, start clearance, delivery, and review dates. Compare competing slots where supplied and explain the shortfall. |
| **Total** | **500** | **329** | The category map covers every scored request. |

The total includes 418 `cost_per_outcome`, 52 `net_value`, and 30 `max_confirmed_outcomes` cases. Those objective labels cut across the reasoning families. The primary classification is for coverage and testing, with an independent case plan derived from request and evidence.

### Overlapping data conditions

Counts below are scored cases with at least one relevant record satisfying the condition. Scope counts use the entire case scope set. Other conditions use cutoff-dated client deliveries in an eligible case scope, select the exact requested event and secondary metric, and ignore report values published after the cutoff except to measure their presence in the release. Visible comparison counts use actual case arm membership, with in-case member deliveries retained for the assignment audit. These categories overlap.

| Observed condition | Cases |
| --- | ---: |
| Ineligible scope present | 332 |
| Multiple eligible scopes | 156 |
| Eligible scope with no scope-dollar cap / a zero scope-dollar cap | 73 / 20 |
| Future ad-limit row / multiple currently available ad-limit rows | 142 / 142 |
| Applicable ad-limit row with remaining unit capacity recorded | 17 |
| Future primary / secondary exact-field report | 53 / 11 |
| Multiple visible primary / secondary exact-field snapshots | 84 / 5 |
| Latest exact primary count pending / settled zero | 31 / 10 |
| Latest exact secondary numerator pending / settled zero | 12 / 12 |
| At least two visible recorded comparison arms / an arm with multiple deliveries | 96 / 14 |
| Visible video-segment records on an eligible client delivery | 26 |

### Contrasts worth testing first

- **Temporal rules.** A forecast that settles before the client's deadline can justify a conditional revisit. It cannot justify today's booking. A pending latest audit can supersede an earlier pass. An explicitly required signed reconciliation can control despite a newer operational snapshot. A published limit with a future effective date leaves today's closure in place.
- **Authority and capacity.** Two signed ad limits can share a scope cap. A named group cap constrains the sum across scopes. The quoted test enrollment count can be smaller than the daily assignment capacity. A lower price or higher historical volume does not override these limits.
- **A/B identification.** The same treatment label can denote disjoint eligible users or a supplemental refill with no reliable cross-list identity. Read member-level assignment notes and report both arms before claiming pooling or credit. In language cases compare the displayed caption and the audience language. In visual cases apply the live approval to the served window or crop. A proposed crop is viable only when authorized on time.
- **Metric and objective differences.** A confirmed zero may trigger creative iteration and leave cost per outcome undefined. A pending count does neither. Fixed blocks optimize expected total units or value, with price and whole units affecting the winner. The account-wide uninstall rate sums counts from distinct booked options. The tightened case adds a second, per-market gate.
- **Uncertainty and cost.** Stripe's two unresolved observations move its worst-case value across the inclusive ceiling when one additional misroute is already observed. Separate audit flags remain independent of eventual verified checkouts. IKEA and Cadbury test readiness can flip on the rollout residual or first available start. Postman's accelerated option can fit cost and timing and still fail its per-arm roster minimum.

## Review of the 37 worked plans

Paired each sample request with its worked output by `case_id`. All 37 have the published header and five valid JSON object arrays. All 37 reconcile exactly to the individual request's budget. There are 59 funded placements, 270 decision-metric entries, and 752 evidence references. Two requests have no allocation and 26 have positive leftover. Seven plans contain proposed tests and two of those also contain a completed test analysis. There are 64 pending secondary entries. The worked set includes all 30 campaign briefs, with additional requests on selected campaigns.

The rows below follow sample request file order. They describe behaviors to verify rather than fixed answers for the application.

| Sample | Campaign | Decision behavior to verify |
| ---: | --- | --- |
| 1 | Starbucks | Analyze both Boston arms with divided cost and guardrail performance. Treat Seattle's late evidence as pending and test one timestamped opener. |
| 2 | IKEA | Exclude the stronger Chicago count belonging to an ineligible audience. Resolve both bookable scopes by ID. |
| 3 | Target | Convert the late-fulfillment cap into the maximum integer failures for the reported cohort. Distinguish an ended market from a failing ad. |
| 4 | Starbucks | Run a pending-guardrail counterfactual and compare settled efficiency independently. |
| 5 | Cadbury | Rank on confirmed claims per $100 and leave amounts above booking caps open. |
| 6 | Postman | Pool spend and qualifying downloads across compatible approved deliveries, while enforcing each market's own failure cap. |
| 7 | AT&T | Count fully activated households with completed ports. Pool the transfer-review counts only after per-market checks. |
| 8 | DailyObjects | Add one return at the same denominator and respect a closed scope. |
| 9 | Apple | Pull the live message and qualifying cost for each distinct market. Price bookings separately. |
| 10 | Samsung | Verify each return cohort and calculate the marginal room after using the current budget. |
| 11 | NVIDIA | Compute the percentage-point shortfall from an inclusive delivery-success floor and choose qualifying inventory. |
| 12 | Barnes & Noble | Compare net contribution per historical media dollar rather than net contribution totals. |
| 13 | Ramp | Explain separate market blockers and mention an on-time conditional revisit. Return a zero-spend plan today. |
| 14 | Fanout | Distinguish scheduling from confirmed publication on two channels and apply a minimum success rate. |
| 15 | DraftKings | Distinguish archived ineligibility from an open audience with zero dollar room. |
| 16 | Red Bull | Reserve the capped top-up, then use other eligible inventory without double-counting the shared scope balance. |
| 17 | Amul | Recognize named local copy and honor the ad-specific closure for the other city. |
| 18 | Renault | Translate no-shows to attendance with the reviewed denominator and retain the featured-trim eligibility definition. |
| 19 | Amazon Grocery | Show a cheaper pending option as conditional and leave closed-market funds unallocated. |
| 20 | Flipkart | Calculate observed starts-to-delivered conversion independently by scope and optimize qualifying orders. |
| 21 | Nike | Report return-rate cushion in percentage points at each approved scope. |
| 22 | PUMA | Identify install leaders, then qualify spend using fulfilled first orders and mature uninstall evidence. |
| 23 | CHAGEE | Compare cancellation counts for the volume leader and the booked ad within the remaining pickup window. |
| 24 | Stripe | Demonstrate observed zero misroutes versus a null pending report, with matching cohort definitions. |
| 25 | Lovable | Accept equality at an inclusive floor and recompute when one verified project is removed. |
| 26 | JBL | Enforce stock-specific and shared-scope caps while sequencing qualified candidates across markets. |
| 27 | Bose | Compute historical net contribution and the effect of reversing one credited order. |
| 28 | Hershey’s | Recompute substitutions after one extra failure against a fixed review cohort. |
| 29 | LinkedIn | Reject an out-of-scope overseas benchmark for spend and select currently open eligible intake. |
| 30 | Cursor | Compare clearing ads at market level and write one controlled starter-test instruction. |
| 31 | GitHub | Rank verified workflow completions and quantify the room for one more increment of spend. |
| 32 | CHAGEE | Show equal-spend package lift, explain the framing/flavor confound, and hold flavor fixed in a follow-up. |
| 33 | Flipkart | Cite a peer delivery-message detail and bundled incentive. Keep benchmark and client authorization separate. |
| 34 | Starbucks | Use CTA clicks per 100 starts for the respective playback segments. Plan a future edit despite a zero rollout budget. |
| 35 | Renault | Explain why a cheaper placement's signed zero cap blocks it now and when reopening would help. |
| 36 | GitHub | Price both test arms against rollout leftover and report the surplus. |
| 37 | GitHub | Apply the signed larger rollout cap to the otherwise related experiment, then report per-arm affordability and the shortfall. |

## Reproduce the primary counts

Run the following Python block from the repository root. It matches request text families for analysis and can emit a case-to-category mapping when called with `--list`. The more specific audit rule precedes placement wording in a request that uses both. Each row is counted once. Use the resulting map for evaluation coverage rather than decision routing.

```python
import csv
import re
import sys
from collections import Counter
from pathlib import Path

RULES = (
    (
        "Signed unit economics",
        r"reservations are full-budget alternatives"
        r"|maximize the contribution from retained eligible units",
    ),
    ("Fixed volume selection", r"book at most one complete block|three fixed booking options"),
    (
        "Audits and bounded guardrails",
        r"the audited rate must be at least|first-attempt routing requirement"
        r"|fixed 100-checkout cohort|signed seven-day reconciliation",
    ),
    (
        "Test budgets and readout dates",
        r"^ikea wants a new york city test|^approve the next ikea bookings"
        r"|^cadbury.s secret santa team wants to try|^the secret santa review is"
        r"|^postman needs its us general-guide rollout|^can the postman team run",
    ),
    (
        "Shared or remaining capacity",
        r"^which additional spend can we"
        r"|^the client has \$\d+ left\. how many dollars can go",
    ),
    (
        "Peer and archive benchmarking",
        r"^a past campaign report looks stronger"
        r"|to set an engagement target for the next creative test"
        r"|^the renault dealer group needs a brief",
    ),
    ("Minimum sample and cutoff", r"^can we commit the last"),
    (
        "Creative placement compliance",
        r"^which existing ad can we fund|^stripe needs one us eastern"
        r"|^a northeast retail partner wants|^at.t needs a dallas"
        r"|^california has one air monarch|^ikea has a single new|^jbl has one california"
        r"|^postman needs one guide placement|^seattle is reopening its pickup"
        r"|^the atlanta grocery account needs|^the california fold8 team wants"
        r"|^the california trade-in placement needs|^the hyderabad account has two"
        r"|^the northeast cursor account is|^the northeast github copilot exercise"
        r"|^the northeast lovable account must|^the panchvati,? nashik amul parlour"
        r"|^a secret santa placement has|^can we fill seattle.s|^finance wants to reserve"
        r"|^la store ops has sent|^la wants to fill a|^product wants to show dailyobjects"
        r"|^seattle has one pickup slot|^the mumbai dailyobjects team needs"
        r"|^the northeast ramp account has|^the renault client is opening"
        r"|^we need a london cadbury|^we need to book the renault",
    ),
    (
        "Completed comparison and attribution",
        r"^the account team credits a|^review the a/b report"
        r"|^california has a proposed change|^decide whether texas should finance"
        r"|^flipkart wants to know whether|^for the northeast github exercise"
        r"|^samsung has a strong fold8|^seattle needs one version of"
        r"|^use the nashik receipt pilot",
    ),
    (
        "Rollout and test design",
        r"^the client asks whether to|^how should we split|^at.t is seeing interest"
        r"|^chagee wants to know whether|^dailyobjects wants buyers to check"
        r"|^fanout wants first-time|^nike wants more first purchases"
        r"|^ramp wants more qualified demo|^renault wants small-fleet buyers",
    ),
    ("Scope reconciliation", r"^where would the next spend|^the latest performance deck credits"),
    ("Funnel and qualified efficiency", r"^which creative earns the next|^the client asks why"),
)

def classify(question):
    for category, pattern in RULES:
        if re.search(pattern, question, flags=re.IGNORECASE):
            return category
    raise ValueError(f"Unclassified request: {question}")

path = Path('dataset/marketing_requests.csv')
with path.open(encoding='utf-8-sig', newline='') as source:
    requests = list(csv.DictReader(source))

classified = [(row['case_id'], classify(row['question'])) for row in requests]
assert len(classified) == len({case_id for case_id, _ in classified}) == 500
if '--list' in sys.argv:
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('case_id', 'primary_capability'))
    writer.writerows(classified)
else:
    for category, count in Counter(category for _, category in classified).most_common():
        print(count, category)
```
