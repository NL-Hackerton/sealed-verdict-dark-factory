# Stage 2 acceptance map (Exposure: ecosystems and the dashboard)

Revision: 1 (commit with this file). Spec: `challenges/exposure/spec/stage-2.md`.
Stage-1 requirements R-1..R-31 in `plan/stage-1/map.md` continue to apply in the copied
`stage-2/` folder, modified by the stage-2 text below. New/changed requirements are numbered
R-32..R-51 so finding ids stay unambiguous across stages. Shipped check sources are held and
not read by any seat; marks say where the shipped sample is not expected to exercise a rule.

## Work items

- **WI-1 Copy and carry-forward**: `stage-2/` starts as an exact copy of accepted `stage-1/`
  (commit `7a1c759`) then extends it; fix auditor stage-1 advice A-1..A-7 in the copied folder
  (A-1 global lock head-of-line at max volume; A-2 planner concentrated-advisory worst case;
  A-3 unkeyed import checksum / derived invariants; A-4 minimal structured logging without
  secrets; A-5 cap/evict close_cache; A-6 shared validation schema module; A-7 chunked-body
  CRLF/trailer robustness). Keep all R-1..R-31 behavior.
- **WI-2 Ecosystems, version orders, records**: ecosystems on packages/records/requests,
  default plain, invalid 422, per-ecosystem version parsing/order/same-version,
  spelling preservation, ordering, GET /exposures ecosystem filter. (R-32..R-42)
- **WI-3 Plans, yanks, freezes, stage-1 import, objective**: grouped slots for non-plain
  upgrades, POST /yanks, POST /freezes, stage-1 export import, and planner beating the
  stage-2 starting policy on world_2 quarter loss. (R-43..R-46, R-51)
- **WI-4 Dashboard**: GET /dashboard self-contained page, all data-testid elements, token
  open/refresh/error states, ecosystem select, 50 rows and row fields/state priority. (R-47..R-50)

## New and modified requirements (verbatim quotes from stage-2.md)

Header: "The stage-1 requirements continue to apply, with the changes below. Numbered section references such as §3 and §9 refer to `stage-1.md`."

### Ecosystems

- **R-32** — "Every package belongs to an **ecosystem**: `plain`, `wren`, `heron` or `crane`. A package is its ecosystem and its name together: `libz` in `wren` and `libz` in `crane` are two packages, each with its own releases and advisories. A deployment may run both."
  Observe: releasing/advisory/scanning same package name in two ecosystems; packages of the same name in different ecosystems have independent releases, advisories, scans and exposures.
- **R-33** — "A release, an advisory and each entry of a scan's `packages` may carry `"ecosystem"`. Without it, the package is in `plain`. Any other value is `422 validation_failed`. Wherever §1-§14 speak of a package, they mean a package in its ecosystem."
  Observe: requests omitting ecosystem default to plain; each of the four valid; unknown/non-string/null/wrong-case -> 422 on releases, advisories, each scan entry, yanks; package identity uses (ecosystem, package) for releases, advisory ranges, scans, exposures, plans.
- **R-34** — "Every record that names a package carries its ecosystem beside it:" examples:
  `{"release": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0}}`,
  `{"advisory": {"advisory_id": "A1", "ecosystem": "heron", "package": "libz", ...}}`,
  `{"deployment": {..., "packages": [{"ecosystem": "heron", "package": "libz", "version": "1.9"}]}}`,
  `{"deployment_id": "d1", "advisory_id": "A1", "ecosystem": "heron", "package": "libz", ...}`,
  `{"plan": {..., "upgrades": [{"deployment_id": "d1", "ecosystem": "heron", "package": "libz", "version": "2.0"}]}}`.
  Observe: POST responses and GETs include ecosystem on release, advisory, deployment packages, exposure rows, plan upgrades, yank response; defaulted plain is returned as "plain" (ruling 1).
- **R-35** — "A deployment's `packages` are in order of ecosystem name, then package name, each compared as a string (§3)."
  Observe: GET /deployments/{id} packages ordering across mixed ecosystems; equal names in different ecosystems sorted by ecosystem first.
- **R-36** — "`GET /exposures` takes one more optional query parameter, `ecosystem`: only the exposures of packages in that ecosystem. Any other value is `422 validation_failed`."
  Observe: ecosystem=plain/wren/heron/crane filters rows; omitted means all; any other value (including empty string, unknown, uppercase) -> 422 validation_failed; combined with deployment_id/limit/after/team scoping.
- **R-37** — "Each ecosystem has its own version text and its own order, below. Where a version is expected (a release, a range, a scan), text that is not a version of the package's ecosystem, or is longer than 64 characters, is `422 validation_failed`. A range's bounds are in its advisory's ecosystem."
  Observe: per-ecosystem invalid/valid version strings across releases/advisories ranges/scans/yanks; >64 char text -> 422; range bounds validated in the advisory's ecosystem; plain rejects wren/heron/crane-only syntax; other ecosystems reject plain-only invalid forms.
- **R-38** — "Two versions are **the same version** when neither is older than the other, even when they are written differently. Every rule that compares versions uses this order, and every rule about a released version means the same version, not the same text."
  Observe: e.g. wren build metadata difference, heron trailing-zero release or epoch 0, crane default revision 0 / epoch; duplicate release of same version written differently -> 409 already_released; scan with equivalent spelling accepted as released; yank by equivalent spelling; upgrade closes/not closes by order; grouped-slot key by version order.
- **R-39** — "Records keep a version as the request that gave it wrote it: a release as released, ranges as published, a deployment's `packages` and an exposure's `version` as the latest scan wrote them, and an upgrade as the plan wrote it."
  Observe: release response/GETs echo exact request spelling; advisory ranges echo exact; deployment packages and exposure version echo latest scan spelling; plan upgrade echoes plan's chosen release spelling (as released, per R-51).
- **R-40** — "Below, a **number** is a non-negative integer written in decimal with at most 9 digits and no leading zero (`0` itself is allowed). Strings compare character by character as in §3." And plain: "As §3: `MAJOR.MINOR.PATCH`, three numbers separated by dots, compared component by component."
  Observe: numbers 0..999999999 no leading zeros; 10-digit or leading-zero numbers invalid across ecosystems where number applies.
- **R-41** — wren:
  "`MAJOR.MINOR.PATCH`, optionally followed by `-` and a pre-release, optionally followed by `+` and build metadata: `1.4.0`, `1.4.0-rc.2`, `1.4.0+exp.7`, `1.4.0-rc.2+exp.7`."
  "- `MAJOR`, `MINOR` and `PATCH` are numbers."
  "- A pre-release and build metadata are each one or more identifiers separated by dots. An identifier is one or more of the characters `0-9`, `A-Z`, `a-z` and `-`."
  "- A pre-release identifier made only of digits is numeric and must be a number. Any other identifier is alphanumeric."
  "Two `wren` versions compare by these rules, in order: 1. `MAJOR.MINOR.PATCH`, as in `plain`. 2. A version without a pre-release is newer than one with a pre-release. 3. Two pre-releases compare identifier by identifier from the left, at the first pair that differs: two numeric identifiers as numbers, two alphanumeric identifiers as strings, and a numeric identifier is newer than an alphanumeric one. A pre-release whose identifiers are all equal to the first identifiers of a longer one is older than it. 4. Build metadata is ignored."
  Observe: through releases/ranges/scans/exposures/plans: grammar acceptance/rejection (empty identifiers, leading-zero numeric prerelease, invalid chars), ordering examples (prerelease vs release, numeric vs alphanumeric, longer prefix, build ignored but spelling kept).
- **R-42** — heron and crane:
  Heron: "An optional epoch and `!`, then a release, then at most one suffix: `2.0`, `1.4.2`, `1!0.3`, `2.0rc1`, `2.0.post3`, `3.1.dev0`."
  "- The epoch is a number. A version without one has epoch 0."
  "- The release is one to five numbers separated by dots."
  "- The suffix is one of `a`, `b` or `rc` followed by a number, or `.post` or `.dev` followed by a number. Nothing else may follow the release."
  "Two `heron` versions compare by these rules, in order: 1. The epoch, as a number. 2. The release, component by component as numbers, the shorter one taken as followed by zeros. 3. The suffix: `.dev` is older than `a`, which is older than `b`, then `rc`, then no suffix, then `.post`. 4. Two suffixes of the same kind, by their number."
  Crane: "An optional epoch and `:`, then an upstream part, then optionally `-` and a revision: `1.2`, `1.2-3`, `2:0.9~rc1-1`, `1.10+dfsg.1`."
  "- The epoch is a number. A version without one has epoch 0."
  "- The upstream part starts with a digit. The upstream part and the revision are each one or more of the characters `0-9`, `A-Z`, `a-z`, `.`, `+` and `~`. A run of digits in either is at most 9 digits long and may have leading zeros."
  "- A version without a revision has revision `0`."
  "Two `crane` versions compare by the epoch, as a number, then the upstream parts, then the revisions. Two parts compare by splitting each, from the left, into alternating runs: a run of characters that are not digits (perhaps empty), then a run of digits (perhaps empty), and so on to the end. Runs compare in turn, at the first pair that differs:
  - Two digit runs compare as numbers; an empty run is 0.
  - Two non-digit runs compare character by character. In this order, `~` is older than the end of a run, which is older than any letter; letters are older than `.`, which is older than `+`. Letters compare as strings."
  Observe: grammar acceptance/rejection and ordering through API behaviours and exposure/plan outcomes; same-version equivalence (heron trailing zeros/0! epoch; crane missing revision/0: epoch).

### Plans

- **R-43** — "In a plan, the upgrades of one `wren`, `heron` or `crane` package to the same version take one slot together, on however many deployments. Each upgrade of a `plain` package takes a slot of its own. Rules 3 and 4 of §1 count slots, not upgrades:
  3. … A plan's upgrades take at most `slots` slots, with at most one upgrade per deployment and package.
  4. A plan's upgrades take fewer than `slots` slots only when no further upgrade allowed by 3 would close an open exposure."
  "Upgrades of `heron libz` to `2.0` on `d1`, `d2` and `d3` take one slot; an upgrade of `heron libz` to `2.1` on `d4` takes a second, and one of `crane libz` to `2.0` a third."
  Observe: POST /plans response with multiple deployments upgraded to same non-plain package+version using one slot; different versions or different ecosystems or plain each cost separate slots; rule 4 counts slots not upgrades; same-version different spellings grouped.
- **R-44** — Yanked releases:
  "`POST /yanks` feed `{"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 9}` -> `200 {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 9}}`."
  "The feed yanks a release that should no longer be installed. `ecosystem` is optional, as for a release; `version` names a released version, and the answer names that release as it was released. A version that has not been released is `409 unknown_release`; a release already yanked is `409 already_yanked`. A yank takes an `Idempotency-Key` as in §12."
  "From the yank on, no plan upgrades to the yanked release: rule 3 of §1 allows only released versions that are not yanked. A scan may still report a yanked release."
  Observe: POST /yanks 200 response echoes release's stored spelling/day; equivalent-spelling request matches; unknown package/version 409 unknown_release; second yank 409 already_yanked; idempotency replay/refusal/reuse; auth feed only; plans never choose yanked release (including rule 4 candidates) while allowing scans of it and keeping existing exposures/plans response unchanged.
- **R-45** — Freezes:
  "`POST /freezes` team (own deployments), ops `{"deployment_id": "d1", "from": 12, "until": 15, "day": 10}` -> `201 {"freeze": {"deployment_id": "d1", "from": 12, "until": 15, "day": 10}}`."
  "`from` is a day, at least `day`; `until` is a day, at least `from`. An unknown deployment, or another team's to a team, is `404 not_found`. A freeze takes an `Idempotency-Key` as in §12."
  "A deployment is frozen on every day from `from` to `until` of each of its freezes. On a day it is frozen, a plan has no upgrade of it, whatever its windows (rule 3 of §1)."
  Observe: freeze creation/response and validation (from<day, until<from, wrong types, extra fields -> 422; missing/invalid Idempotency-Key -> 422; unknown/other team's deployment -> 404; feed/scanner -> 403); plans on days from..until inclusive exclude that deployment even if windows include day; day after until eligible again; multiple freezes union; freeze does not change exposures/weights.
- **R-46** — Stage-1 import:
  "`POST /_test/import` also accepts a document exported by the stage-1 service. Every package in it is in `plain`, and the quarter continues from where the export left it. A response completed before the export is repeated exactly as it was."
  Observe: [no shipped coverage expected — verifier/auditor must test] export from stage-1 service at 7a1c759, import into stage-2 container -> 204; all records/releases/advisories/scans/changes/plans/exposures/highest day/tokens/idempotency responses continue; idempotent replay of pre-export request returns exact original status/body (without injecting ecosystem into stored response); foreign docs still 422 no change.

### Dashboard (ui: true)

- **R-47** — "`GET /dashboard` serves a page for the operations team and needs no token. It is served by the service itself and loads nothing from any other host. Server-side and client-side rendering are both permitted."
  Observe: GET /dashboard no auth 200 HTML; every script/style/image/font reference same-origin or inline/data; no external hosts; works in no-network container.
- **R-48** — data-testid elements table:
  - `dashboard-token`: "Text input for the ops token"
  - `dashboard-open`: "Button. Reads the fleet with the token in `dashboard-token` and shows it"
  - `dashboard-refresh`: "Button. Reads the fleet again, keeping the token and the ecosystem filter"
  - `dashboard-error`: "Visible, with a message, when the token is not the ops token. No part of the fleet is shown with it. Absent or hidden otherwise"
  - `summary-day`, `summary-open-exposures`, `summary-overdue`, `summary-exploited-open`, `summary-risk`: "The five fields of `GET /summary`, each as a plain decimal integer"
  - `exposures-ecosystem`: "`select` with five options, whose values are the empty string (every ecosystem) and the four ecosystems. Choosing one shows the matching exposures"
  - `exposures`: "Container. Its children are the exposure rows: the first 50 exposures of `GET /exposures` in the chosen ecosystem, in that order"
  - `exposure-{deployment_id}/{advisory_id}`: "One exposure's row"
  - `exposure-{deployment_id}/{advisory_id}-package`: "The ecosystem and the package, as `heron libz`"
  - `exposure-{deployment_id}/{advisory_id}-version`: "The exposure's `version`"
  - `exposure-{deployment_id}/{advisory_id}-due`: "The exposure's `fix_by`, as a plain decimal integer"
  - `exposure-{deployment_id}/{advisory_id}-state`: "`exploited` when the exposure is exploited, else `overdue` when it is overdue, else `open`"
  Observe: [UI probe — auditor records audit/stage-2/ui/<sha>.json] browser DOM via Playwright ui-probe; exact attribute names/values; five summary integers match GET /summary; rows match first 50 of GET /exposures (ops, ecosystem filter) in order; package text "<ecosystem> <package>"; due plain integer; state priority exploited > overdue > open; select options/values.
- **R-49** — "Before `dashboard-open` succeeds, no `summary-*` or `exposure-*` element is visible." And R-48's error rule: "Visible, with a message, when the token is not the ops token. No part of the fleet is shown with it. Absent or hidden otherwise."
  Observe: [UI probe] initial page no summary/exposure visible and error hidden/absent; wrong token (team/feed/scanner/unknown/empty) -> dashboard-error visible with message and zero summary/exposures visible; then correct ops token open -> fleet shown, error absent/hidden; refresh keeps token and selected ecosystem after state changes on server; changing ecosystem select updates rows (including changing selected ecosystem then refresh).

### Objective

- **R-50** — "The stage-1 requirements continue to apply, with the changes below. Numbered section references such as §3 and §9 refer to `stage-1.md`."
  Observe: full regression of R-1..R-31 against the stage-2 container (verifier regression_stages [1]): restart durability, idempotency, export/import, check precedence, concurrency/1s, summary/risk, plan rules with stage-2 modifications; shipped stage-2 checks and sealed suite pass.
- **R-51** — "A starting policy: The policy of §14 applies, with every package in its ecosystem, every version compared in that ecosystem's order, slots counted as in "Plans", no deployment frozen on the plan's day and no yanked release. The version an upgrade moves to is the oldest that closes the exposure and leaves the plan's upgrades taking at most `slots` slots; an exposure that no such version closes is passed over, and the walk goes on to the end of the list. The upgrade it adds names the release as it was released."
  Observe: [no shipped coverage expected — objective scoring is hidden] measure with `world_2.make_quarter(seed)` + `world_2.World(world_2.Http(url), 2).play()` + `world_2.audit` + `held.quarter_score` on several fresh seeds chosen by verifier, baseline = verifier's starting-policy build; candidate mean loss must be strictly lower and every quarter audit-clean with every request <=1s. Verifier verdict must include objective block.
