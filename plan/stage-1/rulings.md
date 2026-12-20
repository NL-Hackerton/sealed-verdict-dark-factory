# Stage 1 rulings

RULING 1 (R-19, POST /tokens body)
Text: "The body names exactly one of `role`, `feed` or `scanner`, and `team_id`; anything else is
`422 validation_failed`." and example `POST /tokens ops {"team_id": "t1", "token": "...", "day": 12} -> 200 {"token": {"team_id": "t1", "day": 12}}`.
Decision: the body always carries `token` (new, currently unused, non-empty string) and `day`
(integer >= 0). Caller selector is exactly one of:
  (a) `team_id`: a listed team id -> gives that team a new token; no `role`/`feed`/`scanner` keys;
  (b) `role`: string `"feed"` or `"scanner"` -> gives that role a new token; `team_id` is not
      required (the simulator sends {"role":"feed"|"scanner","token":...,"day":...}); if a known
      `team_id` is also sent alongside `role`, accept it and echo it;
  (c) `feed` or `scanner`: if used as a key, its value must be boolean `true` (same effect as
      `role`), alone or with a known `team_id`.
Any other key, unknown role value, wrong type, missing selector, or two selectors (e.g. `role`
plus `feed`, or `feed` plus `scanner`) is `422 validation_failed`. `token` that any caller ever
held (including reset tokens and replaced tokens) is `409 token_taken`; unknown `team_id` is
`404 not_found`. From the accepted response on, the old token answers `401 unauthenticated` and
the new token acts as the same caller (same team_id, or same global role). Response never
repeats the token; for team tokens it is exactly `{"token": {"team_id": "<id>", "day": <d>}}`,
for feed/scanner tokens `{"token": {"role": "<role>", "day": <d>}}` plus `"team_id"` only if a
team_id was supplied.

RULING 2 (R-10, days)
Text: "After a reset the highest accepted `day` is 0"; "The highest accepted `day` rises only with a `200` or `201` response."
Decision: highest accepted day starts at 0 on reset/import (import restores the exported value).
Any state-changing request that returns 2xx (including a first-time 200/201, and plan/release/
advisory/scan/change/token) raises it to max(current, request day). Replayed idempotent responses
change nothing; refusals change nothing. GET /summary reports the highest accepted day.

RULING 3 (R-25, exposure identity while version changes)
Text: "An exposure is one deployment exposed to one advisory"; "`version` is the version the deployment runs."
Decision: if an advisory stays applicable to a deployment across scans but the deployment now
runs a different version still inside the advisory's ranges, the same open exposure remains
(original opened_day and fix_by) and its `version` field reports the currently running version.
Only closing (not exposed) and reopening creates a new exposure with a new opened_day/fix_by.

RULING 4 (R-12, ranges)
Text: "When both are versions, `introduced` is older than `fixed`."
Decision: a range object must have both keys `introduced` and `fixed` (each a version string or
null); missing/extra keys, wrong types, invalid versions -> 422. `introduced == fixed` or
`introduced` newer than `fixed` when both are versions -> 422. Both null is valid (range
contains every version). `ranges` must be a list of 1..10 ranges.

RULING 5 (R-16, check order and query/header validation)
Text: "the token, what the caller may do, the ids in the path, the body, a repeated key (§12), `stale_time` (§3), then the state the request needs."
Decision: for the POSTs of §12: (1) bearer token known else 401; (2) caller role allowed else
403; (3) path ids syntactically valid and known (404 not_found for unknown deployment/advisory);
(4) body validation including required/extra fields, types, ranges, versions, package names,
duplicate packages and query parameters on GETs -> 422 validation_failed; (5) Idempotency-Key
header missing or not 1..200 chars -> 422 validation_failed; then repeated-key lookup: same key
same path same body -> return stored first response (status and exact body) regardless of
stale_time; same key different path or body -> 409 idempotency_key_reuse; (6) stale_time -> 409;
(7) state errors (unknown team 404, token_taken 409, already_released 409, already_exists 409,
already_exploited 409, unknown_release 409, already_planned 409, other team's deployment 404).
Query parameters on GET /exposures: unknown parameters are ignored; known ones are validated
(limit integer 1..500 default 100, non-integer/out of range -> 422; after must be exactly two
ids joined by `/`, each matching the id pattern -> 422; deployment_id unknown or other team's ->
404; deployment_id matching id pattern is required else 422). Repeated same query parameter ->
422 validation_failed.

RULING 6 (R-27, POST /plans carry-out and rules 3/4)
Text: "A plan changes nothing a deployment runs (§1, rule 1). Each deployment's team carries out the plan's upgrades for it on the plan's day, and the scanner reports the result (§8)."
Decision: POST /plans never mutates deployment packages/exposures itself; it only records the
plan. The team's carry-out is reflected when the scanner's next scan reports it. Windows and
criticality used by the plan on day d are the deployment's latest values from changes with
change day <= d. Rule 4 means: if the number of upgrades is below `slots`, then for every open
exposure (deployment d, advisory a, package p) on a deployment whose windows include d for which
(d,p) has no upgrade in the plan and for which some released version newer than the currently
reported version is outside a's ranges, adding that upgrade would still be allowed (within
slots, no duplicate pair) — so such an upgrade must be present. Upgrades list order is
unspecified; deterministic ordering (by deployment_id, then package) is recommended.

RULING 7 (R-28, summary / overdue / weight)
Text: "`overdue` is true when the highest accepted `day` is greater than `fix_by`"; "risk is the sum of the weights of the open exposures on that day" "with the criticality the deployment has on day `d`".
Decision: expose expiry is strict (`highest_day > fix_by`). In GET /summary and exposure rows,
`exploited` is advisory.exploited_day != null (advisory has been flagged, regardless of whether
exploited_day is in the future/near — in practice accepted day >= exploited_day because the flag
sets the highest accepted day to its day). Weight uses the deployment's criticality as of the
highest accepted day (latest change with change day <= highest day), factor 10 if
exploited_day is not null and exploited_day <= highest day, factor 5 if highest day > fix_by.

RULING 8 (R-30, import validation)
Text: "An import of a document the service did not produce is `422 validation_failed` and changes nothing."
Decision: export emits a self-identifying document (format marker + version + full state,
including idempotency responses, all tokens, holding day). Import validates the marker, version,
and every field/structure before applying; any mismatch, missing field, wrong type, invalid
version/id, unknown marker, invalid JSON -> 422 validation_failed and zero state change (apply
atomically). Export/import/reset require no auth and do not require Idempotency-Key.

RULING 9 (R-15, extra fields / validation)
Text: "A request body, or an object inside it, with a field that is not named for it is `422 validation_failed`."
Decision: enforce exact key sets on reset teams/deployments, token bodies, releases, advisories
and each range, scans and each package entry, changes, plans. Missing required fields and wrong
types (including bool where int is required, int where string is required, null where non-null
required) -> 422 validation_failed. JSON body must be a JSON object for POSTs with bodies;
malformed JSON / empty body -> 422 validation_failed.

RULING 10 (R-31, objective)
Text: "How well a quarter went is its loss (§11). A service that plans better than this policy ends the same quarter with a lower one."
Decision: a complete candidate must pass all functional requirements and, measured in the same
container build with `world_1.make_quarter(seed)` on fresh seeds chosen by the verifier, must
have mean loss strictly lower than the starting policy's on the same seeds. Correctness first:
any WorldError/audit failure or >1s request disqualifies the quarter regardless of loss.
