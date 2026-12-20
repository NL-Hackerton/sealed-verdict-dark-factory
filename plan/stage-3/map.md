# Stage 3 acceptance map (Exposure: dependencies and reading the past)

Revision: 1 (commit with this file). Spec: `challenges/exposure/spec/stage-3.md`.
Stage-1 and stage-2 requirements (R-1..R-51) continue to apply in the copied `stage-3/`
folder, modified by the stage-3 text below. New/changed requirements are numbered
R-52..R-63. Shipped check sources are held and not read by any seat.

## Work items

- **WI-1 Copy and carry-forward**: `stage-3/` starts as an exact copy of accepted `stage-2/`
  (commit `5b4a14d`), committed unchanged first, then extended. Fix auditor stage-2 advice
  B-1..B-7 in the copied folder (B-1 split dense `_make_plan` into helpers with focused
  tests; B-2 document/move dashboard `X-Dashboard-Fleet` protocol; B-3 factor duplicated
  import validation helpers when adding stage-3 fields; B-4 `export()` should take a read
  lock; B-5 index freezes if planning scans them; B-6 unify dashboard select token handling
  with refresh; B-7 record sequence numbers in export to remove same-day plan/scan
  permissiveness or document it). Keep R-1..R-51 behavior.
- **WI-2 Requirement records and `via`**: releases accept/store `requires` and always show
  it; requirement validation; requirement graph between running packages; top-level
  packages; exposure `via` computed on scans/advisory publication and preserved across
  exposure updates. (R-52..R-54)
- **WI-3 Plans with requirements and objective**: rule 3 requirement integrity across a
  deployment's simultaneous upgrades; rule 4 per-deployment upgrade sets; planner matches
  or beats the stage-3 starting policy on `world_3` quarters across profiles
  standard/shared/staggered fresh seeds. (R-55, R-56, R-62)
- **WI-4 Historical reads and legacy import**: `as_of` on GET /exposures, /summary and
  /deployments/{id} with snapshots/history across restarts and export/import; stage-2 and
  stage-1 export import with `as_of >= recorded highest day` restriction; own export/import
  restores history; dashboard and stage-1/2 regressions stay green. (R-57..R-61, R-63)

## New and modified requirements (verbatim quotes from stage-3.md)

Header: "The stage-1 and stage-2 requirements continue to apply, with the changes below. Numbered section references such as §3 and §10 refer to `stage-1.md`; named sections such as "Versions" refer to `stage-2.md`."

### Requirements

- **R-52** — "A release may carry `"requires"`: a list of up to 10 requirements, each naming another package of the same ecosystem and a range of its versions:" example:
  `{"ecosystem": "wren", "package": "app", "version": "2.1.0", "day": 3, "requires": [{"package": "libz", "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}]}`.
  "A release without `requires` requires nothing. Ranges are as in §3, in the ecosystem's order ("Versions"). A requirement names a package other than the release's own, at most once per release. The package it names need not have a release yet. The release record always shows `requires`, `[]` when there is none."
  Observe: POST /releases validation (requires type/list length 0..10, entry keys exactly package+range, package name valid and != release package, at most once, range keys and ecosystem-valid bounds, introduced<fixed when both); response always includes requires ([] when omitted or empty); stored requires returned in export/import; invalid -> 422 validation_failed; release uniqueness/identity unchanged.
- **R-53** — "A package **requires** another on a deployment when the release of the version the deployment runs lists it. The requirement **holds** when the deployment runs the required package at a version inside the requirement's range."
  Observe: requirements resolved from the release whose version is the same version (ecosystem order) as the running version; holds uses required package's running version and range in that ecosystem; requirement on a package not running does not hold; yanked releases still carry their requirements.

### Top-level packages

- **R-54** — "A package a deployment runs is **top-level** when no other package the deployment runs requires it. Every exposure gains `via`: the top-level packages from which the exposure's package can be reached by following requirements between packages the deployment runs, including the package itself when it is top-level. Each is named by its package name, in package order, without repeats; the list is empty when no top-level package reaches it."
  Example: `{"deployment_id": "d1", "advisory_id": "A1", "ecosystem": "wren", "package": "libz", "version": "1.4.0", "via": ["api", "worker"], ...}`.
  Observe: exposure rows always carry `via`; edges are requirements listed by running releases to other running packages (regardless of whether the requirement holds); top-level = no incoming edge; via = sorted package names (no ecosystem prefix) of top-level ancestors reaching the package, itself included when top-level, [] when unreachable/cycle; recomputed when scans change packages (and via historical `as_of` shows via then); unchanged for packages not in that ecosystem.

### Plans

- **R-55** — "Rule 3 of §1 gains a third sentence": "3. … After a deployment's upgrades in a plan are carried out together, every requirement of an upgraded package holds, and so does every requirement on an upgraded package." "A deployment's upgrades on one day are carried out at the same time."
  Observe: POST /plans rules: applying all upgrades of one deployment simultaneously to latest reported versions, for every requirement of an upgraded package and every requirement on an upgraded package (any running package requiring an upgraded package), the resulting deployment must satisfy the requirement (required package running at version inside range); requirements where neither package is upgraded are not constrained; illegal plans rejected by hidden checks/simulator; failures when required package missing.
- **R-56** — "Rule 4 is replaced: 4. A plan's upgrades take fewer than `slots` slots only when no set of upgrades of one deployment, which rule 3 allows to be added to the plan together, would close an open exposure."
  Example text: "For example, a deployment runs `libz`, `api` and `worker` at `1.0.0`. Both clients require `libz` below `1.1.0`, and an advisory covers `libz` below `1.1.0`. The released `api 2.0.0` requires `libz` at `1.1.0` or newer. The released `worker 2.0.0` requires `libz` from `1.1.0` up to, but excluding, `2.0.0`. When the deployment has a window and three slots are available, moving both clients to `2.0.0` and `libz` to `1.1.0` together closes the exposure, so rule 4 requires a plan that takes fewer than three slots to close it. Moving to the also released `libz 2.0.0` would break the worker's requirement. With two slots no set fits, and the exposure may stay open."
  Observe: [partly no shipped coverage expected — verifier/auditor must test with world_3 and targeted API scenarios] when plan slot cost < slots, no single-deployment upgrade set allowed by rule 3 (within remaining slot budget including future slot reuse of same non-plain package+version, requirement integrity, newer non-yanked releases, windows/freeze, at most one per deployment+package) can close any open exposure; sets may require several coordinated upgrades; grouped slot cost counted.

### Reading the past

- **R-57** — "`GET /exposures` and `GET /summary` accept an `as_of` query parameter: a day, an integer from 0 to the highest accepted `day`. Anything else is `422 validation_failed`, checked after `limit` and `after`."
  Observe: exposure/summary queries with as_of in range return historical view; as_of negative/non-integer/above highest/decimal/empty/huge/leading junk -> 422 validation_failed; validation order after limit and after; as_of combined with ecosystem, deployment_id, limit, after, team scoping; repeated as_of -> 422.
- **R-58** — "With `as_of`, the response shows the fleet as it stood at the end of that day, after every request whose `day` was at most `as_of`, and nothing later:" "- The exposures are those open at the end of that day, with the `version` and `via` they had then. `exploited` is whether the advisory's `exploited_day` is at most `as_of`, and `overdue` whether `as_of` is greater than `fix_by`."
  Observe: sequence of days with scans, advisory publications/exploits, plan carry-out scans, changes; GET /exposures?as_of=d matches exposures open at end of d with version/via then, opened_day/fix_by, exploited (exploited_day <= d), overdue (d > fix_by); later closes/opens not reflected; same-day requests all included; ordering/filter/pagination as usual.
- **R-59** — "The summary's `day` is `as_of`, and its counts and `risk` are worked out from those exposures with weights on that day (§11)." "Every other query parameter of `GET /exposures` applies as without `as_of`."
  Observe: GET /summary?as_of=d returns day=d, open_exposures/overdue/exploited_open/risk from historical exposures with criticality as of d, exploited factor if exploited_day <= d, overdue factor if d > fix_by; no as_of returns current highest accepted day; summary ignores ecosystem/filter params (only as_of).
- **R-60** — "`GET /deployments/{deployment_id}` accepts `as_of` too, with the same rule, and shows the deployment as it stood at the end of that day: the criticality and windows it had then, what its latest scan up to that day reported, and that scan's `day` as `last_scan_day` (`null` when there was none)."
  Observe: GET /deployments/{id}?as_of=d before first scan returns packages [] last_scan_day null; after changes returns criticality/windows from latest change day <= d; after scans returns latest scan day <= d packages in ecosystem/package order and last_scan_day that day (same-day later scan wins); team own/ops scoping and 404 unaffected; as_of invalid -> 422.

### Upgrades (legacy import)

- **R-61** — "`POST /_test/import` also accepts a document exported by the stage-2 service. Its releases require nothing, every package keeps its ecosystem, and the quarter continues from where the export left it. A response completed before the export is repeated exactly as it was. After such an import, `as_of` must also be at least the highest `day` the document records; earlier is `422 validation_failed`."
  Observe: [no shipped coverage expected — verifier/auditor must test] export from accepted stage-2 service (5b4a14d) imported into stage-3 -> 204; releases require [] and records keep ecosystem; pre-export idempotent responses replay exact; continuing requests work; GET exposures/summary/deployments with as_of below recorded highest day -> 422 validation_failed; as_of equal restored highest day and above (impossible > highest) works; stage-1 export import continues to work with same restriction (ruling 2); own stage-3 export/import round-trips all state including history so any as_of 0..highest works; foreign/tampered/derived-invariant docs 422 no state change.

### Starting policy / objective

- **R-62** — "The policy of §14 applies, with one change: an upgrade is added only when rule 3 allows it to be added to the plan; the version it moves to is the oldest that closes the exposure and that rule 3 allows. An exposure that no such version closes is passed over. When a walk adds an upgrade, walk the list again. When a walk adds nothing, take the first exposure on the list that a set of upgrades of its deployment, which rule 3 allows to be added to the plan together, would close; add such a set with the fewest upgrades and walk again. Stop when there is none."
  Observe: [no shipped coverage expected — objective scoring is hidden] measure `world_3.make_quarter(seed, profile=p)` across profiles `standard`, `shared`, `staggered` on fresh seeds chosen by verifier with `world_3.World(world_3.Http(url), 3).play()` + `world_3.audit` + `held.quarter_score`; baseline = verifier's stage-3 starting-policy build on the same quarters; candidate mean loss must be strictly lower and every quarter audit-clean with every request <=1s; verdict objective block has per-input profile/seed, value, baseline, mean, lower_is_better.

### Regression continuing requirements

- **R-63** — "The stage-1 and stage-2 requirements continue to apply, with the changes below."
  Observe: full regression of R-1..R-51 in the stage-3 folder (verifier regression_stages [1, 2]): ecosystems/orders/spellings, grouped slots, yanks, freezes, stage-1 import, dashboard DOM contract (ui true; auditor ui/<sha>.json), restart kill -9 durability including history/yanks/freezes/idempotency, check precedence, concurrency/1s.
