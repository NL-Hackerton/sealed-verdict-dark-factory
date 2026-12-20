# Stage 2 requirement gaps — what the shipped checks do not observe

Stage: 2 (Exposure: ecosystems and the dashboard)
Acceptance map: `plan/stage-2/map.md` revision 1 (hub commit `12d4b046cd69aaa1981d819b1e37782d97424d3b`)
Rulings applied: `plan/stage-2/rulings.md` R-32..R-51 and rulings 1..10 (same commit)
Stage-1 requirements R-1..R-31 continue to apply in the copied `stage-2/` folder.
Auditor: this file is the builder's list of what no shipped check asks and what must still be
true. It is written from the requirement text, not from the held check sources.

The shipped sample for stage 2 exercises the new ecosystems, yanks, freezes, stage-1 import
and dashboard only on the happy path. Everything below names how a hidden check or the
auditor will observe it and what the product must do.

## Priority gaps

### G2-1 (R-32, R-33, R-34, R-35) Ecosystem identity, defaults and record shape

- Hidden observation: release/advisory/scan the same package name in two ecosystems
  (`wren libz` and `crane libz`): each has its own releases, ranges, scans, exposures and
  plan upgrades; a deployment runs both in one scan. Omit `ecosystem` -> defaults to `plain`
  and every response record carries `"ecosystem": "plain"`; all four valid values accepted.
  `null`, `""`, wrong case (`Wren`), unknown (`npm`), non-string (`1`) -> `422 validation_failed`
  on releases, advisories, every scan package entry, yanks (and freezes have no ecosystem).
- Product must: key every package state by `(ecosystem, package)` (releases, advisories,
  scans, exposures, plans, yanks); add `ecosystem` to release/advisory/deployment package/
  exposure/plan-upgrade/yank response records; deployment `packages` sorted by ecosystem
  name then package name (raw string order); default `plain` in requests and responses.

### G2-2 (R-37, R-40, R-41, R-42) Version grammars and orders per ecosystem

- Hidden observation: through releases, advisory range bounds, scans (and yanks): valid and
  invalid text for each ecosystem, version >64 chars, non-ASCII, and order-dependent
  behaviours (which version is "newer", whether a range contains a version, whether an
  upgrade closes an exposure, ordering in planner).
  - plain: `MAJOR.MINOR.PATCH`, each a number 0..999999999 with no leading zero; rejects
    wren/heron/crane-only syntax (`1.0`, `1.0.0-rc.1`, `1!1.0`, `1:1.0`, `1.0+dfsg`).
  - wren: numbers; optional `-prerelease` and/or `+build`; identifiers separated by dots of
    `[0-9A-Za-z-]+` (no empty identifiers, no `+`/`_`); numeric pre-release identifiers must
    be numbers (no leading zero, max 9 digits); build metadata syntactically validated but
    ignored in order; release without pre-release > with pre-release; pre-release compare:
    numeric vs numeric as numbers, alphanumeric vs alphanumeric as strings, numeric is newer
    than alphanumeric; equal prefix shorter is older.
  - heron: optional `epoch!` (number, default 0), release 1..5 numbers separated by dots,
    optional suffix `aN`, `bN`, `rcN`, `.postN`, `.devN`; nothing else may follow; compare
    epoch, then release padded with trailing zeros, then suffix rank dev < a < b < rc < none
    < post, then suffix number. Same version across spellings: `1.0` == `1.0.0`, `0!1.0` ==
    `1.0`; ranking `1.0.dev0` < `1.0a0` < `1.0b0` < `1.0rc0` < `1.0` < `1.0.post0`, and same
    suffix compares by number (`1.0a1` < `1.0a2`, `1.0.dev0` < `1.0.dev1`).
  - crane: optional `epoch:` (number, default 0), upstream starting with a digit, optional
    `-revision`; characters `[0-9A-Za-z.+~]`; every maximal digit run in upstream and
    revision <= 9 digits (leading zeros allowed); revision defaults to 0; compare epoch,
    upstream parts, revision parts by alternating non-digit/digit runs (empty digit run = 0;
    non-digit chars order `~` < end-of-run < letters (lexicographic) < `.` < `+`). Same
    version across spellings: `1.2` == `1.2-0` == `1.2-00`; `0:1.2` == `1.2`; `1.02` == `1.2`
    (leading-zero digit runs compare numerically). Rejects empty parts, digit runs >9, missing
    upstream, plain-only dots/triples are valid only if they satisfy the grammar.
- Product must: one strict parser + comparator per ecosystem used everywhere a version is
  expected and compared; range bounds validated in the advisory's ecosystem; >64 chars or
  non-matching text -> `422 validation_failed`.

### G2-3 (R-38, R-39) Same-version equivalence and spelling preservation

- Hidden observation: release same version in different spelling -> `409 already_released`
  (`wren 1.4.0+exp.7` vs `1.4.0`, `heron 1.0` vs `1.0.0` vs `0!1.0`, `crane 1.2` vs
  `1.2-0` vs `1.02` vs `0:1.2`); scan may report any spelling of a released version and the
  deployment/exposure echo the latest scan spelling; yank by an equivalent spelling matches
  the release; plans choose a release and write its stored release spelling; advisory ranges
  echo published spelling; release response echoes released spelling. Build metadata ignored
  in ordering yet kept in stored spelling.
- Product must: version equality by comparator ("neither is older"), release identity by
  `(ecosystem, package, version order)`, store first release spelling, store request
  spellings for ranges/scans/exposures; plan upgrades always use the stored release spelling
  even if scanned/planned from an equivalent spelling.

### G2-4 (R-43, R-51) Grouped slots and rule 4 with slots

- Hidden observation: `POST /plans`:
  - `heron libz` upgrades to the same version on d1/d2/d3 cost one slot; another target
    version on d4 costs a second slot; `crane libz` to 2.0 a third; `plain libz` upgrades
    each cost their own slot even to the same version.
  - same-version spellings group (using normalized order).
  - at most one upgrade per `(deployment_id, ecosystem, package)`.
  - rule 4 counts slots, not upgrades: a plan using fewer slots than `slots` must include a
    closing upgrade for every eligible open exposure (windowed and not frozen on the plan
    day, package pair not already upgraded, some released non-yanked newer closer exists).
  - plan response echo includes `ecosystem` in each upgrade; upgrade version uses stored
    release spelling; plan never mutates deployment packages.
- Product must: plan slot cost = plain upgrades + distinct (ecosystem, package, version
  order) triples among non-plain upgrades; enforce rules 3/4 against slot cost; deterministic
  ordering recommended by (deployment_id, ecosystem, package); keep yanks/freezes in effect.

### G2-5 (R-44) Yanks

- Hidden observation: `POST /yanks` feed, exact body keys `package`, `version`, `day`,
  optional `ecosystem` (default plain): 200 response `{"yank": {"ecosystem", "package",
  "version": <release's stored spelling>, "day": <request day>}}`; unknown release (or wrong
  ecosystem) -> `409 unknown_release`; second yank of same version order (any spelling) ->
  `409 already_yanked`; unknown version text -> 422; version >64 or other ecosystem's syntax
  -> 422; feed only (others 403, missing/unknown token 401); validation order token -> role ->
  body -> Idempotency-Key -> repeated key -> stale_time -> state; accepted yank raises
  high-water day; idempotent replay returns first 200 or first 409 refusal, key reuse -> 409
  idempotency_key_reuse; plan never targets a yanked release even when it is the only closer
  (then rule 4 does not require an upgrade for that exposure); scans may still report yanked
  releases; existing exposures/plans unchanged; yank persists across restart/export/import.
- Product must: persist yanked set keyed by (ecosystem, package, version order); filter
  yanked versions out of all planner target sets (including rule 4 closers); include yanks
  and their idempotency records in export/import/restart.

### G2-6 (R-45) Freezes

- Hidden observation: `POST /freezes` ops or team (own deployment): 201
  `{"freeze": {"deployment_id", "from", "until", "day"}}`; body exact keys, all ints >=0,
  `from >= day`, `until >= from`; invalid/extra/wrong type/bool/negative -> 422; feed/scanner
  -> 403; no/unknown token -> 401; unknown or other team's deployment -> `404 not_found` for
  team (ops unknown -> 404); state errors after stale_time; Idempotency-Key required 1..200,
  replay same key+body returns first 201 or first refusal, changed body/path -> 409
  idempotency_key_reuse, replay before stale_time, survives token rotation/restart/import.
  Plan on day d excludes any deployment with `from <= d <= until` regardless of windows; day
  until+1 eligible again; overlapping/multiple freezes union; freeze does not change
  exposures/weights/summary/scans/changes; freeze works with huge days.
- Product must: persist freezes per deployment; include freeze check in planner candidate
  eligibility (both choosing upgrades and rule 4 coverage); include freeze response in
  export/import/restart; implement the ruling-6 precedence.

### G2-7 (R-46) Stage-1 export import

- Hidden observation: export from the accepted stage-1 service (7a1c759, format marker
  `exposure-stage1-export`, version 1, checksum sha256 over canonical state, `state` with
  stage-1 keys) POSTed to stage-2 `/_test/import` -> 204 without auth or Idempotency-Key;
  every package is `plain`; releases/advisories/scans/changes/plans/exposures/highest day/
  teams/tokens/used_tokens/idempotency continue; replays of pre-export §12 requests return
  the exact original status and body (stored response body not rewritten to add ecosystem);
  reads after import include `"ecosystem": "plain"` on records; stage-2 export of migrated
  state is a valid stage-2 document and round-trips; malformed/foreign/tampered/wrong-type
  docs -> 422 validation_failed and zero state change (atomic); stage-1 huge-day values
  preserved.
- Product must: detect and validate both stage-2 and stage-1 documents, migrate stage-1
  state with all packages in plain, keep stored idempotency response text verbatim, validate
  every field and derived invariant before an atomic replace.

### G2-8 (R-47, R-48, R-49) Dashboard HTTP + DOM contract

- Hidden observation: `GET /dashboard` no token -> 200 HTML; all scripts/styles/images/fonts
  inline or same-origin; no request to any other host (works in no-network container); in
  headless browser at narrow/tablet/wide viewports:
  - initially no `summary-*` or `exposure-*` element visible and `dashboard-error` absent or
    hidden;
  - `dashboard-token` input + `dashboard-open` button: empty, unknown, team, feed, scanner,
    wrong-case token -> `dashboard-error` visible with non-empty text, zero summary-*/exposure-*
    visible; correct ops token -> error hidden/removed, `summary-day`,
    `summary-open-exposures`, `summary-overdue`, `summary-exploited-open`, `summary-risk`
    each show the exact plain decimal integers of `GET /summary`;
  - `exposures-ecosystem` is a select with exactly five options whose values are `""`,
    `plain`, `wren`, `heron`, `crane`; choosing one updates `exposures` children to the
    first 50 rows of `GET /exposures` for that ecosystem in GET order, without manual
    refresh; `""` shows all;
  - `exposures` children are the row elements `exposure-<deployment_id>/<advisory_id>` in
    order; each row has `...-package` text `"<ecosystem> <package>"`, `...-version` the
    exposure's version as stored, `...-due` the fix_by plain decimal integer, `...-state`
    `exploited` if exploited else `overdue` if overdue else `open` (priority exploited >
    overdue > open);
  - `dashboard-refresh` re-reads with the current token input value and current ecosystem
    select, keeping both in the controls; after a server-side state change refresh updates
    summary and rows; wrong token on refresh shows error and hides fleet;
  - no console errors/uncaught exceptions/failed requests for these flows; `data-testid`
    ids interpolated raw (e.g. `exposure-d1/A1-package`).
- Product must: self-contained dashboard page served by the service; render/fetch with
  Authorization Bearer ops token against same-origin endpoints; implement every data-testid
  and state priority exactly; hide all fleet fields until an open succeeds and on any error.

### G2-9 (R-50, R-1..R-31 regression) Stage-1 behaviour under stage-2 changes

- Hidden observation: every stage-1 check re-run against stage-2, with records now carrying
  ecosystem. Watch interactions: default plain keeps stage-1 requests working; stage-1 exact
  response shapes now include `ecosystem`; `GET /exposures` supports old query params plus
  `ecosystem` (unknown other params ignored, repeated known params 422, empty/unknown
  ecosystem 422); exposure `version`/`package`/`ecosystem` fields; deployment ordering by
  (ecosystem, package); plan upgrade entries include ecosystem and grouped-slot rules;
  version parsing per ecosystem means plain still rejects non-plain forms; reset creates
  plain-only empty state; export/import includes new yanks/freezes/ecosystem data; check
  precedence, stale_time/high-water, idempotency, token rotation, kill -9 restart, summary
  arithmetic, pagination, 50 concurrent requests and 1s deadline still hold.
- Product must: preserve all stage-1 contracts while extending payloads/validation; keep
  old endpoints working with omitted ecosystem.

### G2-10 (R-51) Objective with world_2

- Hidden observation: play `world_2.make_quarter(seed)` through HTTP with
  `world_2.World(world_2.Http(url), 2).play()` and `world_2.audit` on several fresh seeds;
  score loss against the starting policy (ecosystem order, grouped slots, no frozen day,
  no yanked release, oldest closing version keeping slot cost <= slots, stored release
  spelling). Any WorldError/audit failure or request >1s disqualifies.
- Product must: pass every rule (including grouped slots, yank/freeze handling, spellings)
  and yield strictly lower mean loss than the starting policy on fresh seeds.

### G2-11 (A-1..A-7 carry-forward) Stage-1 advice fixed in stage-2

- Hidden observation / verification by code + load probes:
  - A-1 global RLock head-of-line at absolute volume: 50 concurrent mixed requests must
    each answer within 1s at data-volume limits; look for read snapshots/finer locking or
    another bounded-latency design.
  - A-2 planner concentrated-advisory worst case: construct a volume-allowed dataset with
    many advisories/releases on one package and verify `POST /plans` stays under 1s;
    planner should index/target only the best closing version per advisory subset.
  - A-3 import checksum/derived invariants: a crafted document with recomputed checksum that
    violates derived invariants (e.g. open exposure not matching deployment package/ranges,
    plan exceeding slots or naming non-released/yanked version, unknown deployment in
    freeze, yank of unreleased version, scan naming unknown release) must be rejected 422
    with no state change.
  - A-4 observability: minimal structured logging to stderr (no tokens/secrets) replacing
    fully suppressed request logging.
  - A-5 close_cache bounded/capped or evicted, no unbounded growth.
  - A-6 validation schema shared/reused between service validation and transfer validation
    (no drifting duplicate rules).
  - A-7 chunked Transfer-Encoding parser validates chunk CRLF and rejects/ignores malformed
    trailers properly; malformed chunked bodies -> 422 envelope, never crash/hang.

## Remaining new requirements — hidden observations and product obligations

- **R-32/R-33/R-34/R-35** — see G2-1. Also `GET /exposures` row carries ecosystem, package,
  version, opened_day, fix_by, exploited, overdue; exposure identity is (deployment,
  advisory) with package pair (ecosystem, package); advisories only apply to matching
  ecosystem.
- **R-36** — `GET /exposures?ecosystem=`: plain/wren/heron/crane filters; omitted = all;
  `ecosystem=` empty, unknown, uppercase -> 422 validation_failed; combines with
  deployment_id, limit, after, team scoping; repeated ecosystem param -> 422.
- **R-37** — invalid version for package's ecosystem -> 422 at releases, advisory ranges,
  scans, yanks; >64 chars -> 422; range bounds validated in advisory ecosystem.
- **R-38/R-39** — see G2-3; same version by order; stored spellings in responses.
- **R-40** — number grammar (0..999999999, no leading zero) in every ecosystem's number
  positions; leading zeros/10-digit numbers invalid where "number" applies (plain parts,
  wren parts and numeric prerelease, heron epoch/release/suffix, crane epoch; crane part
  digit runs allow leading zeros but max 9 digits).
- **R-41/R-42** — see G2-2; ordering through exposure closure and plan choice.
- **R-43** — see G2-4.
- **R-44** — see G2-5.
- **R-45** — see G2-6.
- **R-46** — see G2-7.
- **R-47/R-48/R-49** — see G2-8.
- **R-50** — see G2-9.
- **R-51** — see G2-10.

## Auditor probe plan (executed against each candidate sha)

1. Fresh clone at the candidate sha; `factory/bin/heavy -- factory/bin/offline-check stage-2 --keep`;
   verify stage-1 requirements still hold (re-run stage-1 probe adapted for ecosystem fields
   plus raw stage-1 expectations where they still apply), A-1..A-7 code re-review, and stage-2
   HTTP probe covering G2-1..G2-9 (ecosystems, spellings, version grammar/order matrix,
   grouped slots, yanks, freezes, precedence, idempotency, restart, export/import including
   stage-1 export generated by the accepted stage-1 service).
2. Run kill -9 restart probe on stage-2 state (yanks/freezes/ecosystems planned/idempotency).
3. Run browser ui-probe with scenarios under `audit/stage-2/` covering dashboard initial,
   wrong tokens, ops open, summary integers, ecosystem filter options, 50-row ordering,
   row package/version/due/state priority, refresh after server-side change, before-open
   invisibility, no external hosts; commit result JSON to `audit/stage-2/ui/<full-sha>.json`.
4. Objective on fresh seeds with `world_2.make_quarter` / `World(..., 2)` / `audit` vs the
   starting policy; record numbers in the review.
5. Load/timing (including concentrated-advisory planner and 50 concurrent requests) and
   maintainability review; commit `audit/stage-2/review/<full-sha>.md` starting PASS or BLOCK
   and post the verdict to @lead and @builder.
