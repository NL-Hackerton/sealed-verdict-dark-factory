# Stage 1 acceptance map (Exposure)

Revision: 1 (commit with this file). Spec: `challenges/exposure/spec/stage-1.md`.
Shipped check sources are held (not read by any seat); the marks below say which requirements
the shipped sample is not expected to exercise, so the verifier's sealed suite and the
auditor's gap audit must cover them from the requirement text. Every requirement R-k is
observable only through HTTP against the built container (plus process kill/restart for R-13).

## Work items

- **WI-1 Foundation and contract**: container build/start, persistence across crash-restart,
  runtime contract, error envelope and precedence, days/versions/names/ranges validation,
  callers and tokens, idempotency keys, reset, export/import, concurrency/limits. (R-6..R-17,
  R-27, R-28, parts of R-11..R-13)
- **WI-2 Domain state and reads**: releases, advisories (+exploited, GET), scans, deployments
  (+GET, changes), exposure lifecycle, exposures listing/pagination, summary and risk.
  (R-18..R-26, R-29)
- **WI-3 Plans and loss minimisation**: POST /plans correctness (rules 3/4, slots, one plan
  per day, upgrade application by teams + scanner report), plus a planner that beats the
  starting policy on quarter loss measured with `world_1.py`/`held.py`. (R-3, R-4, R-25, R-29)

## Requirements

### Scope rules (apply to all operations, including concurrent requests and retries)

- **R-1** — "What a deployment runs is what its latest scan reported. Nothing else changes it."
  Observe: GET /deployments/{id} before/after plans and other requests; only POST scans and
  the plan-carry-out scanner report change `packages`.
- **R-2** — "A deployment is exposed to an advisory exactly while it runs the advisory's package at a version inside one of the advisory's ranges."
  Observe: GET /exposures after scans, advisory publication, exploit flag, plan carry-out.
- **R-3** — "A plan upgrades only deployments whose windows include the plan's day, only packages the deployment runs, and only to a released version newer than the one it runs. It makes at most `slots` upgrades and at most one per deployment and package."
  Observe: POST /plans response; check windows (`day mod 7`), package currently run, released version newer, <= slots, unique (deployment_id, package).
- **R-4** — "A plan makes fewer than `slots` upgrades only when no further upgrade allowed by 3 would close an open exposure."
  Observe: POST /plans response with slots > available useful upgrades; verify no remaining allowed closing upgrade exists.
- **R-5** — "An exposure's fix-by day is set when the exposure opens and never changes."
  Observe: GET /exposures before and after POST /deployments/{id}/changes (new criticality/windows), advisory severity is immutable; fix_by constant for an open exposure.

### Delivery, deployment, resource limits

- **R-6** — "Deliver an HTTP service, a `Dockerfile` and a `RUN.md` with a command that builds and starts the service without manual setup. Language, framework and storage are unrestricted."
  Observe: clean checkout of stage-1/, build Dockerfile offline-capable, run documented command; `factory/bin/offline-check stage-1`.
- **R-7** — "The submitted `Dockerfile` is built, the resulting image is started with `-e PORT=<port>` and a port mapping, and only its HTTP behaviour is exercised. Runtime networking has no outbound access."
  Observe: offline-check container run with `-e PORT`; no outbound network at runtime.
- **R-8** — "CPU 2 vCPU; Memory 3 GiB; Start to first healthy response 60 s; Concurrent requests up to 50 in flight; Data volume up to 20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories, 30 packages per deployment and 180 days; Per-request timeout 1 s (10 s for POST /_test/reset and POST /_test/import); Outbound network available during docker build, none at run time; Disk kept across a restart of the container."
  Observe: timed requests, 50 concurrent requests, load at the data volume, container restart.
- **R-9** — "State survives a restart of the container, including one that gives the process no chance to shut down: every response the service has sent stays true after it."
  Observe: [no shipped coverage expected — verifier/auditor must test] kill -9 the container/process, restart on same disk, replay GETs/retries; idempotency responses and state intact.

### Days and versions (§3)

- **R-10** — "Every request that changes state carries `day`, an integer 0 or more. The service takes the day from the request and never from its own clock. A request whose `day` is lower than the highest `day` the service has accepted is refused with `409 stale_time`, changing nothing. The highest accepted `day` rises only with a `200` or `201` response. A day `d` is in a deployment's windows when `d mod 7` is one of its `windows`."
  Observe: stale request -> 409 stale_time and no state change; refused (4xx) requests do not raise high-water day; equal day accepted; windows via plan day.
- **R-11** — "A version is `MAJOR.MINOR.PATCH`: three non-negative integers of at most 9 digits each, separated by dots, with no leading zero (`0` itself is allowed) and nothing else. Versions compare component by component, as numbers: `1.10.0` is newer than `1.9.0`. Any other text where a version is expected is `422 validation_failed`."
  Observe: POST releases/advisories/scans with valid/invalid version strings (leading zeros, 10 digits, missing parts, whitespace/non-string) -> 422; ordering via exposures/ranges.
- **R-12** — "A range is `{\"introduced\": <version or null>, \"fixed\": <version or null>}`. A version `v` is inside it when `introduced` is null or `v` is at least `introduced`, and `fixed` is null or `v` is older than `fixed`. When both are versions, `introduced` is older than `fixed`."
  Observe: advisory creation validation (missing/extra keys, both null, introduced >= fixed -> 422) and exposure boundary checks (v == introduced inside, v == fixed outside).
- **R-13** — "A package name matches `^[a-z0-9][a-z0-9-]{0,63}$`. Ids (`team_id`, `deployment_id`, `advisory_id`) match `^[A-Za-z0-9_.:-]{1,64}$`. Wherever names or ids give an order, they compare as strings, character by character."
  Observe: invalid names/ids -> 422 (reset/deployments/advisories/query); ordering of packages, deployments, exposures.

### Runtime contract (§4)

- **R-14** — "`GET /health` returns `200` once the service is ready."
  Observe: poll GET /health until 200 inside 60 s.
- **R-15** — "Errors are `{\"error\": {\"code\": \"<code>\", \"message\": \"<text>\"}}` with the status given in this document. A malformed body, a missing field, a wrong type or a value out of range is `422 validation_failed`. A request body, or an object inside it, with a field that is not named for it is `422 validation_failed`. An unknown id in a path is `404 not_found`."
  Observe: malformed JSON, missing fields, wrong types, out-of-range values, unknown/extra fields at any nesting level -> 422 validation_failed; unknown path ids -> 404 not_found; error envelope shape on every error path.
- **R-16** — "A request is checked in this order, and the first failure is the response: the token, what the caller may do, the ids in the path, the body, a repeated key (§12), `stale_time` (§3), then the state the request needs."
  Observe: [no shipped coverage expected — verifier/auditor must test] compound-invalid requests (e.g. bad token + unknown id; wrong role + bad body; unknown id + bad body; bad body + stale day; stale day + unknown release; idempotency reuse vs stale_time) must return the error of the earliest failing check.
- **R-17** — "`POST /_test/reset` replaces all state with the body below and returns `204`. An invalid body is `422 validation_failed` and changes nothing." Reset body: teams [{team_id, token}], deployments [{deployment_id, team_id, criticality 1..5, windows non-empty distinct ints 0..6}], feed_token, scanner_token, ops_token; "Ids and tokens are unique non-empty strings. ... Every deployment's `team_id` is a listed team. After a reset the highest accepted `day` is 0 and there are no releases, advisories, scans or plans."
  Observe: 204 then clean state; invalid bodies (duplicate ids/tokens, empty token, unknown team_id, bad criticality/windows, extra fields) -> 422 and no change; highest day reset to 0; no auth needed.

### Callers (§5)

- **R-18** — "Every endpoint except `/health` and the `/_test/` endpoints requires `Authorization: Bearer <token>`. A missing or unknown token is `401 unauthenticated`. A token that is known but not allowed to make the call is `403 forbidden`." Caller matrix: feed may publish releases/advisories and flag exploited; scanner reports scans; team reads its own deployments and exposures; ops asks for plans, changes deployments, gives new tokens, reads every deployment/exposure/advisory and summary. "Another team's deployment is `404 not_found` to a team, not `403`."
  Observe: every endpoint with missing/unknown token -> 401; wrong-role tokens -> 403; other team's deployment -> 404; unknown path for own vs other team distinction.
- **R-19** — "`POST /tokens` ops `{\"team_id\": \"t1\", \"token\": \"...\", \"day\": 12}` -> `200 {\"token\": {\"team_id\": \"t1\", \"day\": 12}}`. Ops gives the feed, the scanner or a team a new token. The body names exactly one of `role`, `feed` or `scanner`, and `team_id`; anything else is `422 validation_failed`. An unknown team is `404 not_found`. A token that any caller holds or has held is `409 token_taken`. From then on the caller's old token is unknown and the new one acts as that caller. The answer does not repeat the token."
  Observe: role/feed/scanner token replacement (old -> 401, new works as role), team token replacement (old 401, new sees same team), response omits token, reuse of old/current token -> 409 token_taken, invalid bodies -> 422, unknown team -> 404. Ambiguity ruled in rulings.md (R-19).

### Releases (§6)

- **R-20** — "`POST /releases` feed `{\"package\": \"libz\", \"version\": \"1.2.0\", \"day\": 0}` -> `201 {\"release\": {\"package\": \"libz\", \"version\": \"1.2.0\", \"day\": 0}}`. A package exists once it has a release. Releasing a package and version that are already released is `409 already_released`."
  Observe: 201 body, duplicate -> 409 already_released, validation of package/version/day, idempotency (R-27), package existence implied by release.

### Advisories (§7)

- **R-21** — "`POST /advisories` feed `{\"advisory_id\": \"A1\", \"package\": \"libz\", \"ranges\": [...], \"severity\": 75, \"likelihood\": 120, \"day\": 3}`. `ranges` holds 1 to 10 ranges. `severity` is an integer from 0 to 100 and `likelihood` an integer from 0 to 1,000 (per mille). The package need not have a release yet. A known `advisory_id` is `409 already_exists`. Accepted: `201` with `{\"advisory\": {... \"published_day\": 3, \"exploited_day\": null}}`." And: "An advisory already flagged is `409 already_exploited`. `GET /advisories/{advisory_id}` (ops) returns `{\"advisory\": {...}}`." And `POST /advisories/{advisory_id}/exploited` feed `{\"day\": 9}` -> `200 {\"advisory\": {..., \"exploited_day\": 9}}`.
  Observe: create/get/flag responses and status codes; bounds and range count; package without release allowed; unknown advisory_id on exploded/GET -> 404; published_day/exploited_day fields; exposure effect on publication/flag.

### Deployments and scans (§8)

- **R-22** — "`POST /deployments/{deployment_id}/scans` scanner `{\"day\": 4, \"packages\": [{\"package\": \"libz\", \"version\": \"1.0.0\"}]}` -> `200 {\"deployment\": {...}}`. The list replaces everything the deployment runs; an empty list means it runs nothing. A package listed twice is `422 validation_failed`. A package and version that have not been released is `409 unknown_release`."
  Observe: scan response and subsequent GET; replacement semantics; empty list; duplicate package -> 422; unreleased pair -> 409 unknown_release; unknown deployment -> 404; exposure open/close on scan; last_scan_day.
- **R-23** — "`GET /deployments/{deployment_id}` team (own), ops -> `{\"deployment\": {\"deployment_id\", \"team_id\", \"criticality\", \"windows\", \"packages\": [{\"package\", \"version\"}], \"last_scan_day\"}}`. `packages` is in package order. `last_scan_day` is `null` before the first scan."
  Observe: shape, package ordering, null last_scan_day, team own vs other team 404, ops all.
- **R-24** — "`POST /deployments/{deployment_id}/changes` ops `{\"day\": 20, \"criticality\": 5, \"windows\": [1, 4]}` -> `200 {\"deployment\": {...}}`. A change carries `day` and at least one of `criticality` and `windows`, each as in §4. From the change's `day` on, the deployment has the new values: its record, its weights (§11) and the plans asked for after the change (§10) use them. A change does not move the fix-by day of an exposure already open."
  Observe: changes at day d, check GET, plan windows/criticality from day d, summary risk uses new criticality, existing fix_by unchanged; missing both fields -> 422; extra fields -> 422; unknown deployment -> 404.

### Exposures (§9)

- **R-25** — "An exposure is one deployment exposed to one advisory (§1, rule 2). It opens on the day rule 2 starts to hold, through a scan or through the advisory's publication, and closes on the day it stops holding. An exposure that closes and later holds again is a new exposure." Fields: `{"deployment_id", "advisory_id", "package", "version", "opened_day", "fix_by", "exploited", "overdue"}`. "`version` is the version the deployment runs. `fix_by = opened_day + 7` for `severity` 90 or more, `+ 30` for 70 to 89, `+ 90` for 40 to 69 and `+ 180` below 40. `exploited` is true once the advisory has an `exploited_day`. `overdue` is true when the highest accepted `day` is greater than `fix_by`."
  Observe: exposures across scans/publication/exploit/plan; reopen after close is new opened_day/new record; fix_by boundaries; exploited/overdue flags relative to highest accepted day.
- **R-26** — "`GET /exposures` returns `{\"exposures\": [...], \"has_more\": bool}`: the open exposures in `deployment_id` order, then `advisory_id`. A team sees only its own deployments' exposures; ops sees all. Optional query parameters: `deployment_id` (only that deployment's), `limit` (1 to 500, default 100) and `after` (`<deployment_id>/<advisory_id>`: the list continues with the exposures that sort after it). A `deployment_id` that is unknown, or is another team's to a team, is `404 not_found`. A `limit` outside its range or an `after` that is not two ids joined by `/` is `422 validation_failed`."
  Observe: ordering, pagination with limit/after/has_more, filters, team scoping, error codes for bad after/limit/unknown deployment; and unknown/extra query params? (not specified as error; do not reject unless required).

### Plans (§10)

- **R-27** — "`POST /plans` ops `{\"day\": 7, \"slots\": 12}` -> `201 {\"plan\": {\"day\": 7, \"slots\": 12, \"upgrades\": [{\"deployment_id\": \"d1\", \"package\": \"libz\", \"version\": \"1.2.0\"}]}}`. `slots` is an integer from 0 to 1,000. The plan follows rules 3 and 4 of §1. There is one plan per day: asking for a plan for a day that already has one is `409 already_planned`. An upgrade closes an exposure when the advisory's ranges do not contain the upgrade's version. A plan changes nothing a deployment runs (§1, rule 1). Each deployment's team carries out the plan's upgrades for it on the plan's day, and the scanner reports the result (§8)."
  Observe: status/body; validation of day/slots; 409 already_planned; rules 3/4; at most one per (deployment, package); upgrade closes exposure after carry-out (simulator sends the scan); upgrades list ordering? (not specified; deterministic is fine).

### Risk and summary (§11)

- **R-28** — "An open exposure's **weight** on day `d` is `weight = criticality × severity × (10 if the advisory's exploited_day ≤ d else 1) × (5 if d > fix_by else 1)` with the criticality the deployment has on day `d` (§8). `GET /summary` (ops) returns the fleet as of the highest accepted `day`: `{\"day\": 41, \"open_exposures\": 212, \"overdue\": 9, \"exploited_open\": 14, \"risk\": 187400}`. `exploited_open` counts open exposures whose `exploited` is true. `risk` is the sum of the weights of the open exposures on that day. A quarter's **loss** is the sum, over its days, of the weights of the exposures that hold once that day's plan has been carried out."
  Observe: GET /summary values against independently computed truth after sequences of scans/advisories/exploits/changes/plans; risk exactness.

### Retries (§12)

- **R-29** — "`POST /releases`, `POST /advisories`, `POST /advisories/{id}/exploited`, `POST /deployments/{id}/scans`, `POST /deployments/{id}/changes`, `POST /tokens` and `POST /plans` require an `Idempotency-Key` header of 1 to 200 characters; a missing or invalid one is `422 validation_failed`. Keys are scoped to the caller, not to its token: a caller keeps its keys when it gets a new token. Repeating a request with the same key and the same body returns the first response again, status and body, and changes nothing: no second release, advisory, scan, change or plan. That includes a first response that was a refusal. The same key with a different body or on a different path is `409 idempotency_key_reuse`. A repeat is recognised before the `stale_time` check, so a retry of an earlier request still returns its response. A repeat is recognised after a restart of the container (§2)."
  Observe: [partly no shipped coverage expected — verifier/auditor must test] replay same key+body returns identical status/body and no duplicate effect (including refusal replay); key reuse with different body/path -> 409; key survives token rotation (scoped to caller); missing/long/empty key -> 422; replay after stale day; replay after crash-restart.

### State transfer (§13)

- **R-30** — "`GET /_test/export` returns a JSON document from which `POST /_test/import` restores the service: the teams, deployments and tokens of the reset, every release, advisory, scan, change, new token, exposure and plan, the highest accepted `day`, and the completed responses of §12. A successful import returns `204`. After an import, the service behaves as the exporting one would have. The format of the document is the service's own. An import of a document the service did not produce is `422 validation_failed` and changes nothing."
  Observe: [no shipped coverage expected — verifier/auditor must test] export on A, reset/change B, import into B (204), compare all reads/summary/plans/idempotent replays with A; import garbage/foreign JSON -> 422 and unchanged; invalid JSON -> 422; no auth required (under /_test/).

### Objective (§11, §14)

- **R-31** — "How well a quarter went is its loss (§11). A service that plans better than this policy ends the same quarter with a lower one." Starting policy quoted verbatim:
  "For a plan, list each open exposure on a deployment whose windows include the plan's day and which some released version newer than the one the deployment runs would close. Rank them by weight on that day, highest first; on a tie, the lower `deployment_id`, then the lower `advisory_id`. Take them in order: if the plan has no upgrade yet for that deployment and package, add one to the oldest released version newer than the one the deployment runs that lies outside every range of that advisory. Stop when the plan has `slots` upgrades or the list ends."
  Observe: measure with `world_1.make_quarter(seed)` + `world_1.World/audit` + `held.quarter_score(loss, start_loss)` on several fresh seeds, compare against a build of the starting policy; must be strictly better than baseline (lower mean loss) and never break a rule. [no shipped coverage expected — objective scoring is hidden; verifier must include objective block in verdict.]
