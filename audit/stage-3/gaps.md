# Stage 3 requirement gaps — what the shipped checks do not observe

Stage: 3 (Exposure: dependencies and reading the past)
Acceptance map: `plan/stage-3/map.md` revision 1 (hub commit `117362eb499fef73719f005ba76ac3379081abb6`)
Rulings applied: `plan/stage-3/rulings.md` R-52..R-63 and rulings 1..9 (same commit)
Stage-1/2 requirements R-1..R-51 continue to apply in the copied `stage-3/` folder.
Auditor: this file is the builder's list of what no shipped check asks and what must still be
true. It is written from the requirement text, not from the held check sources.

The shipped sample for stage 3 exercises `requires`/`via`, rule 3/4 and `as_of` mainly on
the happy path. Everything below names how a hidden check or the auditor will observe it
and what the product must do.

## Priority gaps

### G3-1 (R-52) Release `requires` validation and record shape

- Hidden observation: `POST /releases` with/without `requires`: body keys allowed
  `ecosystem` (optional), `package`, `version`, `day`, `requires` (optional). `requires`
  must be a list of at most 10 objects (0..10); empty list valid, equivalent to omitted;
  each object exact keys `package` and `range`; `package` matches package regex and is not
  the release's own package name; duplicate required package names -> 422; `range` exact
  keys `introduced`/`fixed`, each null or a version valid in the release's ecosystem
  (<=64 chars); both versions require introduced older than fixed in that ecosystem's
  order; both null valid. Invalid types/extra keys/version syntax/range count/duplicate/
  self-requirement -> 422 validation_failed. Other POST endpoints given `requires` -> 422
  extra field. Response release record ALWAYS includes `"requires"` (stored list as given,
  `[]` when omitted or empty); duplicate release identity unchanged (409 already_released
  on same version order any spelling, even if requires differ); export/import stores
  `requires`; yanking a release does not lose/change its `requires`.
- Product must: strict schema validation in shared schema module; store requires per
  release `(ecosystem, package, version order)`; echo in release view/export/import.

### G3-2 (R-53, R-54) Requirements resolution, top-level packages and exposure `via`

- Hidden observation:
  - Requirements of a running package come from the release whose version is the SAME
    version (ecosystem order) as the running version, regardless of spelling (e.g. heron
    running `1.0.0` uses release `1.0`'s requires; wren build metadata spelling still same
    release) and regardless of yank status.
  - Requirement holds when deployment runs the required package at a version inside the
    range; missing required package does not hold.
  - Graph for `via` per deployment: directed edge package -> required package only when the
    required package is ALSO running on that deployment; edges exist whether or not the
    requirement holds (version outside range still an edge). Top-level packages = running
    packages with no incoming edge. Exposure's `via` = sorted package names (no ecosystem
    prefix) of top-level packages that can reach the exposure's package via edges,
    including itself when top-level; no repeats; `[]` when no top-level package reaches it
    (dependency cycle with no top-level entry). Requirements are within one ecosystem, so
    via only names packages of the exposure's ecosystem; packages with the same name in
    different ecosystems do not connect.
  - `via` always present in every GET /exposures row (and presumably in dashboard data if
    page doesn't display it); recomputed when deployment's scanned packages change (and
    when new releases/requires make different requirements? Note requires are fixed at
    release time; edges depend on running releases; a scan changing running version to
    another released version can change edges/requires; changing deployment's package set
    can change top-level/via); not changed by exploit flag or freeze; historical `as_of`
    shows via as it was at end of that day.
  - Complexity: chains, diamonds (multiple top-level ancestors sorted unique), cycles with
    a top-level entry (via includes entry ancestors), cycles with no top-level entry ([]),
    self-loop impossible (self-requirement 422), duplicate names across ecosystems,
    unreachable components.
- Product must: persist requires with releases; compute reachability per exposure
  whenever its deployment packages change; persist via history for `as_of` (see G3-5).

### G3-3 (R-55) Rule 3 requirement integrity across simultaneous upgrades

- Hidden observation: via target API plan audit and `world_3` audit:
  - For each deployment, apply all its plan upgrades simultaneously to its latest scanned
    packages. Every upgrade must target a released non-yanked version newer than running,
    a package the deployment runs, deployment windowed and not frozen on plan day, at most
    one upgrade per `(deployment, ecosystem, package)`.
  - After applying U_d: for every running package p (resulting version) and every
    requirement (dep, range) of p's release: if p is upgraded OR dep is upgraded, then dep
    must be running after simulation and its resulting version must lie inside range. If
    neither p nor dep is upgraded, the requirement is not constrained. Requirements of
    upgraded packages come from the upgraded target release; requirements on upgraded
    packages come from the requiring package's release (upgraded target if it is also
    upgraded).
  - Failure cases: upgrading client to a version requiring libz >= X without upgrading
    libz (and current libz too old); upgrading libz to a version outside a client's
    requirement without upgrading client; upgrading libz to 2.0 when worker 2.0 requires
    libz <2.0; upgraded package requires a package not running on deployment; requirement
    violated only via newly required range of target release; requirement that holds before
    and after is fine; requirements satisfied by an already-new enough running package
    need no extra upgrade; coordinated simultaneous upgrade (clients + dependency) valid.
  - Plans produced by POST /plans must always satisfy rule 3 per deployment (never emit
    illegal upgrade or illegal set); rule 3 is checked on the final plan as a whole.
- Product must: when selecting any upgrade(s) for a deployment, validate the requirement
  closure for that deployment's resulting package versions; implement closure/graph
  reasoning for both single upgrades and multi-upgrade sets.

### G3-4 (R-56, R-62) Rule 4 per-deployment upgrade sets and grouped slot reuse

- Hidden observation: when plan slot cost C < slots, for every open exposure (d,a,k,v) there
  must be NO set S of additional upgrades of deployment d such that:
  (i) cost(plan + S) <= slots (cost plain each + distinct non-plain
  (ecosystem, package, version order));
  (ii) every upgrade in S allowed by rule 3: d windowed on plan day, not frozen, package d
  runs, target released non-yanked newer than version in d's latest scan before plan, at
  most one upgrade per (d, ecosystem, package) including pairs already upgraded in plan;
  (iii) carrying out plan's upgrades for d plus S together leaves every requirement of/on
  every upgraded package (plan upgrades for d and S) holding (ruling 3 rules); and
  (iv) S (possibly with other packages) moves k to a version outside a's ranges closing
  the exposure.
  - Sets may require several coordinated upgrades: e.g. libz + client A + client B together
    (three plain upgrades cost 3; close only with slots>=3; with slots2 no set fits);
    closure can require cascading upgrades of multiple requiring clients; grouped non-plain
    slots: S may reuse an already-paid slot of the same non-plain package+version order
    used by another deployment in the plan or by the same deployment's plan upgrade
    (cost 0 extra), or add a new version cost 1; plain always costs 1 per upgrade.
  - Rule 4 must count slots not upgrades: a plan with C<slots must not leave any closable
    exposure when a permitted set fits in remaining budget; plans with C==slots are not
    required to close more; if no set fits within budget exposure may stay open.
  - Satisfied requirements where neither side upgraded must NOT force upgrades; targets must
    be released, non-yanked, newer; cycles/no solution handled.
  - Objective (world_3): plays standard/shared/staggered profiles through HTTP; plan must
    be audit-clean and beat starting policy mean loss on fresh seeds across all profiles,
    every request <=1s.
- Product must: rule 4 search over per-deployment upgrade sets (possibly multi-upgrade)
  under slot budget, yanks/freezes/windows/newer/non-yanked/requirement closure and grouped
  slot reuse; keep planner fast at volume; match/beat starting policy.

### G3-5 (R-57, R-58, R-59, R-60) `as_of` validation and historical fleet reads

- Hidden observation:
  - `as_of` on GET /exposures, GET /summary, GET /deployments/{id}: decimal non-negative
    integer string `^[0-9]+$` (leading zeros accepted), value 0..highest accepted day;
    empty, negative, +, spaces, dots, letters, huge (>4300 digits or numeric > highest)
    -> 422 validation_failed, never 500. On /exposures validation order token -> role ->
    limit -> after -> ecosystem -> as_of -> state deployment_id 404; repeated known params
    including repeated as_of -> 422; unknown query params ignored; summary ignores unknown
    filter params and validates only as_of; deployments path permission/scope rules stay,
    invalid as_of before 404 state check (invalid as_of + unknown/other team's deployment ->
    422).
  - History at end of day d = after all accepted state-changing requests with request day
    <= d and nothing later; must work for every d 0..highest including days with no
    requests (same as previous day), across kill -9 restart, and via own stage-3
    export/import.
  - GET /exposures?as_of=d: exposures open at end of d (opened_day<=d and not closed by
    day<=d / reopened rows handled), with `version` and `via` as of d (same open exposure
    version/via can change across days while staying open: later scan version update or
    requiring package change must not leak backward), opened_day/fix_by as opened,
    exploited = advisory.exploited_day <= d (not merely non-null), overdue = d > fix_by;
    ordering/filter deployment_id/ecosystem/limit/after/team scoping/has_more computed on
    historical rows. Same-day later accepted scan wins.
  - GET /summary?as_of=d: day=d; open_exposures/overdue/exploited_open/risk from historical
    exposures; risk uses criticality as of d (latest change day <= d, reset values
    before), severity, factor 10 only if exploited_day <= d, factor 5 if d > fix_by.
    Omitting as_of = current highest day state.
  - GET /deployments/{id}?as_of=d: criticality/windows from latest change day <= d (reset
    values if none), packages from latest scan with day <= d (sorted ecosystem/package,
    spelling of that scan), last_scan_day that scan's day (null if none <=d even if later
    scan exists), team own/ops scoping.
  - Changes at day d, exploit at day d, advisory publication at day d, scan at day d,
    plan does not change packages; same-day ordering of multiple scans; horizon days.
- Product must: record enough history (scan events/order, change events, exposure
  version/via/close/reopen events or snapshots) durably in SQLite and export/import; serve
  reads reconstructed for any d without mutating current state; never use current values
  for past days.

### G3-6 (R-61, ruling 7) Stage-2 and stage-1 export import + `as_of` restriction

- Hidden observation:
  - Export from accepted stage-2 service (5b4a14d format `exposure-stage2-export` v2) and
    from accepted stage-1 service (7a1c759 format `exposure-stage1-export` v1) POSTed to
    stage-3 /_test/import -> 204 without auth/key; releases get `requires: []`; stage-2
    ecosystems/spellings/yanks/freezes/plans/exposures/tokens/highest day preserved; stage-1
    packages migrated plain; stored §12 responses replay byte-identical (no ecosystem/
    requires injection into stored bodies); continuing requests work; own stage-3 export
    of migrated state valid.
  - After legacy import, as_of must be >= highest day recorded in the document; as_of <
    highest -> 422 validation_failed on exposures/summary/deployments; as_of == highest
    returns restored state; as_of > highest -> 422. (Own stage-3 export/import restores
    full history so every 0..highest works.)
  - Foreign/malformed/tampered/derived-invariant-violating docs (including stage-3
    invariants: requires validity, history consistency, exposure via/version history)
    -> 422 validation_failed and no state change (atomic).
- Product must: detect three document formats (v1, v2, v3), migrate with requires=[], track
  whether full history exists (legacy import floor), preserve stored idempotent response
  strings verbatim, validate all fields and derived invariants before atomic replace.

### G3-7 (R-63, B-1..B-7, R-1..R-51 regression) Stage-1/2 continuity and advice fixes

- Hidden observation:
  - Full R-1..R-51 regression: ecosystems, version orders/spellings, grouped slots, yanks,
    freezes, stage-1/2 import, dashboard DOM contract (ui probe on /dashboard), restart
    kill -9, precedence, concurrency, summary arithmetic, pagination.
  - Stage-3 response records: releases include requires; exposures include via in addition
    to ecosystem/package/version/opened_day/fix_by/exploited/overdue; other records
    unchanged. Dashboard exposure rows still exact first 50 rows order/fields/state
    priority; extra via field in API does not break page.
  - B-1 planner `_make_plan` split into named helpers with focused tests.
  - B-2 dashboard fleet JSON protocol documented or moved to dedicated endpoint; UI still
    passes no external host/console checks.
  - B-3 duplicated import validation factored when adding stage-3 fields/requires.
  - B-4 export() uses read lock not write lock.
  - B-5 freezes indexed/capped for plan scanning (or documented bounded).
  - B-6 dashboard ecosystem select uses current token input value consistently with refresh
    (e.g. rotate token, type new token in input without clicking refresh, change select
    should work as the new token; wrong token in input on select change should show error
    and hide fleet).
  - B-7 same-day plan/scan permissiveness in import: either record sequence/order numbers
    in export and validate, or keep legitimate same-day carry-out scans accepted and
    document the trade-off; ensure crafted doc cannot hide non-newer target behind
    same-day scan if fixed.
- Product must: preserve all stage-1/2 contracts while adding requires/via/as_of/history;
  fix B-1..B-7 without regressions.

## Remaining requirements — hidden observations and product obligations

- **R-52** — see G3-1. Body exact keys with optional ecosystem/requires; requires 0..10;
  each {package, range}; package valid != self; unique; range exact keys, ecosystem
  versions <=64, introduced<fixed; release record always requires; invalid -> 422.
- **R-53** — see G3-2. Same-version release resolution, yanked releases keep requires,
  requirement holds check for rule 3.
- **R-54** — see G3-2. via list sorted unique top-level ancestors, [] for cycles with no
  top-level entry, always present in exposure rows.
- **R-55** — see G3-3. Rule 3 requirement integrity of/on upgraded packages after
  simultaneous carry-out.
- **R-56** — see G3-4. Rule 4 set search per deployment under slot budget.
- **R-57** — see G3-5. as_of parsing/validation/order on exposures, summary, deployments.
- **R-58** — see G3-5. exposures as_of: open set, version, via, exploited, overdue.
- **R-59** — see G3-5. summary as_of: day, counts, risk with criticality/exploited/overdue.
- **R-60** — see G3-5. deployment as_of: criticality/windows/packages/last_scan_day.
- **R-61** — see G3-6. stage-2/1 import requires [], exact §12 replay, legacy as_of floor.
- **R-62** — see G3-4. world_3 objective across standard/shared/staggered profiles.
- **R-63** — see G3-7. regression + B-1..B-7 + dashboard.

## Auditor probe plan (executed against each candidate sha)

1. Fresh clone at candidate sha; `factory/bin/heavy -- factory/bin/offline-check stage-3 --keep`;
   verify stage-1/2 regressions (`audit/stage-2/probe.py`, `stage2_probe.py`,
   `stage1_import_probe.py`, `restart_probe2.py`), B-1..B-7 code/UI review.
2. Stage-3 HTTP probe covering G3-1..G3-6: requires validation/shape, graph/via cases
   including cycles, rule 3/4 scenarios incl. the spec libz/api/worker example and
   coordinated upgrade sets, grouped slot reuse, yanks/freezes, as_of matrix over a
   multi-day history with version/via/criticality/exploit/overdue changes across kill -9
   restart, stage-2/1 legacy fixtures + as_of floor, own export/import history, crafted
   import invariants.
3. Browser ui-probe on the continued dashboard with scenarios under `audit/stage-3/` and
   strict DOM check including B-6 token input behavior; commit `audit/stage-3/ui/<sha>.json`.
4. Objective with `world_3.make_quarter(seed, profile=p)` for p in
   standard/shared/staggered, fresh seeds, baseline starting policy vs candidate through
   HTTP with world_3.World(..., 3).play() + world_3.audit (also audit days="all" where
   feasible); record per-profile numbers in review.
5. Load/timing, maintainability review; commit `audit/stage-3/review/<full-sha>.md`
   starting PASS or BLOCK and post verdict to @lead and @builder.
