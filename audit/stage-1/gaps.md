# Stage 1 requirement gaps — what the shipped checks do not observe

Stage: 1 (Exposure)
Acceptance map: `plan/stage-1/map.md` revision 1 (hub commit `67710566251c7ca7f995422a9f9c828a8c590311`)
Rulings applied: `plan/stage-1/rulings.md` R-1..R-31 (same commit), all 10 rulings.
Auditor: this file is the builder's list of what no shipped check asks and what must still be
true. It is written from the requirement text, not from the held check sources.

The shipped sample plays seeded quarters through one HTTP client: reset, releases, advisories,
exploit flags, token rotation, scans, changes, plans, `GET /deployments/{id}`,
`GET /advisories/{id}`, `GET /exposures` (always `limit=500` + `after`), `GET /summary`, and a
single replay of the last request with its key. Everything below is therefore either not
touched or touched only on the happy path. Each row names how a hidden check can observe the
requirement and the observable behaviour the product must implement.

## How to use this list

The builder should treat every "product must" line as an acceptance criterion with an HTTP
observation, even where the shipped sample is silent. The auditor will probe these against the
candidate container in `audit/stage-1/probe.py` and record the result in
`audit/stage-1/review/<sha>.md`.

## Priority gaps

### G-1 (R-9, R-8) Restart durability, including kill -9

- Hidden observation: start the container on a persistent volume, drive a sequence that
  creates every kind of state (reset, releases, advisories, scans, changes, token rotations,
  plans, idempotent responses), record all read responses; `docker kill`/`kill -9` the process
  (no graceful shutdown), restart the container against the same disk, and re-read every
  endpoint. Then replay an earlier `Idempotency-Key` request and confirm the stored response is
  still returned.
- Product must: persist every accepted state change and every stored §12 response durably
  before answering, so every response already sent stays true (no in-memory-only state, no
  write-behind that a SIGKILL can lose). The highest accepted `day`, tokens, exposures
  (opened_day/fix_by), plans and idempotency records all survive. Restart must not require a
  reset or a warm-up beyond the 60 s healthy deadline.

### G-2 (R-16) Check precedence — first failure wins

- Hidden observation: compound-invalid requests whose failures fall in different precedence
  classes and assert the status/code of the earliest check:
  bad/absent token + unknown path id -> 401; wrong-role token + bad body -> 403; unknown path
  id + malformed body -> 404; malformed body + repeated Idempotency-Key vs stale day -> 422;
  stale day + unknown release/team/advisory -> 409 `stale_time` (not 404/409 state error);
  repeated key with same body but stale day -> the stored first response, not `stale_time`.
  Also: `Idempotency-Key` validation missing/too long before `stale_time`.
- Product must: implement the literal order token -> caller permission -> path ids -> body ->
  repeated key -> `stale_time` -> state. Note that the repeated-key lookup happens **before**
  `stale_time` (R-29) but **after** body validation (ruling 5).

### G-3 (R-10) `stale_time` and the high-water day

- Hidden observation: accept day 10 (2xx); send day 9 -> `409 stale_time` and assert nothing
  changed (reads before/after identical, summary `day` unchanged); send day 10 again -> accepted;
  send a request that is refused 4xx at day 20 -> assert highest accepted day stays 10; send a
  GET (no day) -> no change. Reset -> highest day 0. Import restores the exported day (R-30).
- Product must: one persisted high-water mark; only a 2xx that carries a `day` raises it (to
  `max(current, day)`); all other paths leave it untouched; refusal is the error envelope with
  code `stale_time` and status 409. The service never uses its own clock.

### G-4 (R-29) Idempotency beyond the last request

- Hidden observation (each is a gap in the shipped sample):
  - same key + same body replayed after later day-changing requests (including when the day is
    now stale) -> identical status and exact body, no duplicate effect;
  - replay of a **refusal** (e.g. `409 already_released`, `422`) returns the same refusal;
  - same key + different body -> `409 idempotency_key_reuse`; same key on a different path ->
    `409 idempotency_key_reuse`;
  - key scoped to the **caller** not the token: rotate the caller's token (`POST /tokens`), then
    replay with the new token and the old key -> first response; the new token still owns keys;
  - missing, empty, >200-char, or non-string key -> `422 validation_failed`;
  - replay after a container kill/restart -> first response (see G-1).
- Product must: store `(caller-identity, path, body) -> (status, body)` durably; compare body
  exactly (normalised as the service stores it) and path; return stored answer before
  `stale_time`; persist keys per caller across token rotation and restart.

### G-5 (R-30) Export/import, atomicity and foreign rejection

- Hidden observation: on instance A build rich state, `GET /_test/export`; reset A or import
  into fresh B (`POST /_test/import` -> 204); compare every read, summary, plan result and §12
  replay with A. Then import each malformed document (non-JSON, JSON that is not an object,
  missing marker/version, missing or wrong-typed fields, foreign JSON `{}`/`{"foo":1}`) ->
  `422 validation_failed` and the target's prior state is **unchanged** (read-back identical).
  Also: no auth required for `/_test/export` and `/_test/import`; export/import need no
  `Idempotency-Key`; 10 s timeout budget.
- Product must: emit a self-identifying document (format marker + version + full state:
  teams/deployments/tokens, releases, advisories incl. published/exploited days, scans,
  changes, token history, exposures, plans, highest day, completed §12 responses). Validate the
  whole document before mutating; apply atomically (a rejected import changes nothing).

### G-6 (R-18) Authentication, authorisation and 404 scoping

- Hidden observation: every endpoint with no token and with an unknown token -> `401
  unauthenticated`; each wrong-role token on each protected endpoint -> `403 forbidden`; a team
  reading another team's deployment (`/deployments/{id}`, scans/changes are not team-readable,
  `GET /exposures?deployment_id=`) -> `404 not_found`, not 403; ops may read every deployment,
  advisory, exposure, summary; feed may only publish/flag; scanner only report scans.
- Product must: centralise the caller matrix; bearer parsing exact; unknown token 401 even when
  the path id is also unknown (precedence G-2); other-team deployment indistinguishable from
  unknown id.

### G-7 (R-19) Token rotation semantics

- Hidden observation: rotate a team token and a feed/scanner token: old token -> 401, new token
  acts as the same caller (same team / same role); response body never contains the new token;
  reusing any token ever held (including a reset token and a replaced token) -> `409
  token_taken`; `POST /tokens` bodies: each selector form in ruling 1 (`team_id`, `role`,
  boolean `feed`/`scanner`), two selectors -> 422, unknown role -> 422, missing `token`/`day`
  -> 422, extra key -> 422, unknown `team_id` -> 404; token history survives restart and is
  included in export/import.
- Product must: maintain a persisted set of every token ever issued/holding; rotation atomically
  invalidates the old token and maps the caller identity to the new token; keys stay scoped to
  the caller (G-4).

### G-8 (R-8) Concurrency, 1 s latency and the data volume

- Hidden observation: 50 requests in flight (mixed reads and writes) with a 1 s per-request
  deadline (10 s for reset/import); a write burst of duplicate-safe requests; a data set at the
  §2 maximum (20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories, 30
  packages per deployment, 180 days); assert no request exceeds its budget, no 5xx, no lost
  update, exposures/summary remain consistent; start-to-first-healthy within 60 s; memory stays
  within 3 GiB, CPU within 2 vCPU.
- Product must: serialise writes safely (transaction or lock) so concurrent scans/changes/plans
  do not corrupt state or idempotency records; keep every plan and `GET /summary` under 1 s at
  the maximum volume; avoid O(n²) over the full 3,000-release × 300-deployment space where it
  breaks the deadline; honour exactly one plan per day under races (the loser gets
  `409 already_planned`, or the retry rule, never two plans).

### G-9 (R-3, R-4) Plan rules at the boundaries

- Hidden observation, all through `POST /plans` (+ carry-out via scans):
  - windows: a deployment with `day mod 7` not in `windows` is never upgraded; boundary days
    `d` with `d mod 7` equal to each window value are included;
  - only packages the deployment actually runs (after latest scan) may be upgraded; an upgrade
    to a version already running or older, or unreleased, must never appear;
  - `slots=0` -> `upgrades: []`; `slots` above useful upgrades -> fewer upgrades only when no
    allowed closing upgrade remains (rule 4); `slots=1000` accepted;
  - at most one upgrade per `(deployment_id, package)`;
  - an upgrade closes an exposure when the advisory's ranges do not contain the target version;
    rule 4 counts every open exposure on a windowed deployment with an available closer;
  - plans do not change what runs; only the scanner's later report does (R-1);
  - `POST /plans` for an existing day -> `409 already_planned`, including a concurrent duplicate;
  - validation: `slots` outside 0..1000, wrong type, missing/extra field -> 422; day missing ->
    422; stale day -> 409 (after the plan-exists state? see precedence G-2).
- Product must: implement rules 3 and 4 literally and deterministically; use the deployment's
  windows/criticality as of `day` (latest change with change day <= `day`); never mutate
  packages; order upgrades deterministically (by `deployment_id`, then package).

### G-10 (R-28) Weight / summary arithmetic and edge days

- Hidden observation: independently compute `risk`, `overdue`, `exploited_open`,
  `open_exposures` and `day` after combinations of criticality changes, exploit flags at
  `exploited_day == day`, overdue boundaries (`day == fix_by` is not overdue; `day == fix_by+1`
  is), and future `exploited_day` (not yet a factor). Check the criticality used is the one on
  the highest accepted day, and that a closed exposure drops out of every count.
- Product must: `weight = criticality × severity × (10 if exploited_day <= day else 1) ×
  (1 else 5 if day > fix_by)`, summed over open exposures at the highest accepted day, with the
  deployment's criticality as of that day; strict overdue comparison.

### G-11 (R-31) Objective — beat the starting policy

- Hidden observation: play `world_1.make_quarter(seed)` on several fresh seeds, score with
  `held.quarter_score(loss, start_loss)`, and require a strictly lower mean loss than the
  starting policy while never breaking a rule or exceeding 1 s.
- Product must: satisfy correctness first (any `WorldError`, audit difference or >1 s request
  scores the quarter 0); then plan at least as well as the §14 policy on fresh seeds. The
  shipped sample is not the measurement.

## Remaining requirements — hidden observations and product obligations

### R-1 — latest scan is the truth

- Hidden: after plans, advisory publications, exploit flags, token rotations and changes, a
  deployment's `packages`/`last_scan_day` must be unchanged; only a scan (or the plan carry-out
  reported through a scan) moves them.
- Product: all non-scan endpoints are read-only with respect to `packages`.

### R-2 — exposure exactly while inside ranges

- Hidden: boundaries where `v == introduced` (inside), `v == fixed` (outside), `introduced`/
  `fixed` null, multiple ranges, split ranges. Exposures must open/close on the next scan or
  advisory publication, never sooner/later.
- Product: recompute applicability from the latest reported packages and the advisory ranges on
  every scan, advisory publication and exploit flag (flag does not open/close).

### R-5 — fix_by set at open, never moves

- Hidden: open an exposure, then `POST /deployments/{id}/changes` on a later day; `fix_by` and
  `opened_day` unchanged. Also severity bands: 90+ -> +7, 70..89 -> +30, 40..69 -> +90,
  <40 -> +180 (test 90, 89, 70, 69, 40, 39).
- Product: store `opened_day` per open exposure and derive `fix_by` once from the advisory
  severity at open; changes never recompute it.

### R-6 / R-7 — clean delivery

- Hidden: clean checkout of `stage-1/`, `docker build` (network allowed at build), run the
  documented `RUN.md` command verbatim with `-e PORT=<port>` and a mapping, no manual setup;
  runtime has no outbound access.
- Product: self-contained `Dockerfile` (all deps baked in), a `RUN.md` command that works
  verbatim from the stage folder, no runtime downloads, no hidden native dependency on the
  judge host.

### R-11 — version validation

- Hidden: releases/advisories/scans/upgrades with leading zeros (`01.2.3`), 10-digit parts,
  missing parts (`1.2`), extra parts, whitespace, empty, non-string, negative -> 422
  `validation_failed`; ordering `1.10.0 > 1.9.0`, `0.0.0` valid.
- Product: one strict parser `^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$` used
  everywhere a version is expected, and numeric tuple comparison.

### R-12 — range validation and containment

- Hidden: range missing `introduced`/`fixed`, extra keys, non-version values, `introduced >=
  fixed` when both present, both null (valid = all versions), 1..10 ranges (0 and 11 -> 422);
  containment boundaries above.
- Product: exact key set per range; validate versions; enforce ordering; containment with
  null semantics.

### R-13 — names, ids and ordering

- Hidden: invalid package names (`Libz`, leading `-`, 65 chars, empty, underscore) and ids
  (empty, 65 chars, spaces, slashes) -> 422 where a name/id is expected; ordering of packages in
  `GET /deployments`, exposures by `(deployment_id, advisory_id)`, pagination lexicographic.
- Product: apply the two regexes to reset, releases, advisories, scans, query `deployment_id`,
  `after` ids; sort by raw string order.

### R-15 — error envelope and strict bodies

- Hidden: every error path returns `{"error":{"code":...,"message":...}}`; malformed JSON/empty
  body/non-object body -> 422; missing field, wrong type (bool where int, int where string,
  null where required) -> 422; unknown field at any nesting level (reset teams/deployments,
  token body, release, advisory, each range, scan, each package entry, change, plan) -> 422;
  unknown path id -> 404.
- Product: strict schema validation with exact key sets at every level and one error renderer;
  never leak stack traces or a non-envelope body.

### R-17 — reset validation and atomicity

- Hidden: valid reset -> 204 and clean state (day 0, no releases/advisories/scans/plans);
  duplicate team ids/tokens, empty/non-string ids/tokens, unknown deployment `team_id`,
  criticality outside 1..5 or wrong type, empty/duplicate/out-of-range `windows`, extra fields,
  missing `feed_token`/`scanner_token`/`ops_token` -> 422 and **no state change**; no auth
  required; 10 s budget.
- Product: validate the whole body before swapping state; swap atomically; reset the high-water
  day and idempotency/key/token histories as specified.

### R-20 — releases

- Hidden: 201 exact echo; duplicate `(package, version)` -> `409 already_released` (persisted,
  also after restart); invalid package/version/day -> 422; a repeated key returns the first 201
  or the first 409; a package with no releases is not "known" elsewhere.
- Product: enforce uniqueness, persist releases, and use idempotency before state errors.

### R-21 — advisories

- Hidden: 201 exact shape (`published_day`, `exploited_day: null`); known `advisory_id` ->
  `409 already_exists`; exploitable once -> 200 with `exploited_day`, second -> `409
  already_exploited`; unknown advisory on exploited/GET -> 404; `severity` 0..100,
  `likelihood` 0..1000, ranges 1..10, package may be unreleased; `GET` (ops only) shape.
- Product: persist advisory, flag once, bounds-check, expose `GET /advisories/{id}` only to ops.

### R-22 — scans

- Hidden: list replaces (including removal of omitted packages and empty list); duplicate
  package -> 422; unreleased `(package, version)` -> 409 `unknown_release`; unknown deployment
  -> 404; scanner-only (403 for others); response `deployment` shape; `last_scan_day` updates;
  exposures open/close on the scan; repeated key after restart returns the first scan.
- Product: replace the deployment's package set atomically, validate all entries first, then
  update exposures.

### R-23 — deployment read

- Hidden: exact shape; `packages` in package order; `last_scan_day` null before any scan (a
  freshly reset deployment never scanned); team own -> 200, other/unknown -> 404; ops all.
- Product: one serialiser; `last_scan_day` null until first scan.

### R-24 — changes

- Hidden: day + at least one of criticality/windows (both absent -> 422; extra keys -> 422);
  from the change's day on the record/summary/plans use new values; existing `fix_by` unchanged;
  unknown deployment -> 404; ops-only; repeated key idempotent.
- Product: store a change history keyed by day and evaluate criticality/windows as of the
  relevant day; never move `fix_by`.

### R-25 — exposure lifecycle

- Hidden: opens via scan and via advisory publication; closes on scan/advisory change; reopen
  after close creates a new record with a new `opened_day`/`fix_by`; `version` tracks the
  currently running version while it remains inside (ruling 3); `exploited` becomes true on
  flag; `overdue` strict.
- Product: exposure identity `(deployment_id, advisory_id)` while continuously applicable;
  store `opened_day`; recompute `version` on scan; close/reopen semantics.

### R-26 — exposures listing and pagination

- Hidden: default `limit=100`; `limit` 1..500 (0/501/non-int -> 422); `after` must be exactly
  `<deployment_id>/<advisory_id>` with both matching the id pattern -> 422 otherwise; ordering;
  `deployment_id` filter (unknown/other team -> 404, own -> filtered); team scoping; `has_more`
  correctness at exact page boundaries; repeated query parameter -> 422 (ruling 5); unknown
  query parameters ignored.
- Product: stable string ordering, cursor continuation strictly after `after`, correct
  `has_more`, team/ops scoping and 404 rule.

### R-27 — plans (also G-9)

- Hidden: 201 shape; `slots` 0..1000; one plan per day -> `409 already_planned`; rules 3/4;
  do not mutate packages; carry-out reported by scanner; validation and idempotency; concurrent
  duplicate handled.
- Product: persist one plan per day keyed by day; honour all of the above.

### R-28 — summary (also G-10)

- Hidden: exact values as of the highest accepted day after arbitrary sequences; `day` equals
  the high-water mark; counts only open exposures.
- Product: derive summary from persisted state; exact integer arithmetic.

### R-29 — retries (also G-4)

- Product: see G-4; additionally note keys are per caller, not per token, and survive restart.

### R-30 — state transfer (also G-5)

- Product: see G-5.

### R-31 — objective (also G-11)

- Product: beat the starting policy on fresh seeds without breaking correctness.

## Auditor probe plan (executed against each candidate sha)

Container: built from the candidate's `stage-1/` in this clone with
`factory/bin/heavy -- factory/bin/offline-check stage-1 --keep` (or the stage's documented
`RUN.md` when it needs a persistent volume for the restart test), service stopped by exact
container id afterwards.

1. **Contract sweep** — health; every endpoint with no/unknown/wrong-role token (401/403);
   other-team 404; malformed/extra-field/type/range bodies (422 envelope); unknown ids (404);
   precedence compounds (G-2).
2. **Domain sweep** — releases (dup), advisories (bounds, dup, exploit twice, GET), scans
   (replace, dup package, unknown_release, empty), changes (both-absent, later-day effect),
   exposures (open/close/reopen, fix_by bands, exploited, overdue), pagination (`limit` bounds,
   `after` malformed, default 100), summary arithmetic recomputed independently (G-10).
3. **Day/stale** — high-water mark and `stale_time` with no-change assertions (G-3).
4. **Idempotency** — same-key replay (incl. refusal), different-body/path reuse, token-rotation
   scoping, missing/long key, replay after `stale_time` (G-4).
5. **Plans** — rules 3/4 boundary cases, `slots=0`, one-per-day race, no mutation before scan
   (G-9).
6. **Restart kill -9** — persist, kill, restart, re-read, replay (G-1).
7. **Export/import** — round-trip equality, malformed/foreign rejection with no change (G-5).
8. **Load/timing** — 50 concurrent mixed requests, 1 s deadline; maximum-volume dataset and
   summary/plan latency (G-8).
9. **Objective** — `world_1.make_quarter(seed)` on fresh seeds with `held.quarter_score`
   against the starting policy (G-11).
10. **Maintainability** — structure, naming, duplication, error handling, logging (no secrets),
    configuration via environment (`PORT`), and `RUN.md` executed verbatim.

Any failed item above that maps to a named requirement is a blocking finding; maintainability
observations that do not break a requirement are recorded as advice.
