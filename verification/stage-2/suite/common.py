"""Shared HTTP client, fixtures and assertions for the Exposure stage-1 suite."""
from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.parse

CHECKS = []


def check(cid):
    def wrap(fn):
        CHECKS.append((cid, fn))
        return fn
    return wrap


class Failure(AssertionError):
    pass


def fail(msg):
    raise Failure(msg)


def eq(got, want, what=""):
    if got != want:
        raise Failure(f"{what}: got {got!r}, expected {want!r}")


def ok(cond, what=""):
    if not cond:
        raise Failure(what or "condition failed")


class Resp:
    def __init__(self, status, raw, elapsed):
        self.status = status
        self.raw = raw
        self.elapsed = elapsed
        try:
            self.body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            self.body = None


class Client:
    def __init__(self, base_url, timeout=1.0):
        u = urllib.parse.urlparse(base_url)
        if u.scheme != "http":
            fail(f"suite supports http base urls, got {base_url!r}")
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 80
        self.prefix = u.path.rstrip("/")
        self.timeout = timeout
        self.conn = None
        self.last = None

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def request(self, method, path, token=None, body=None, key=None, raw=None,
                params=None, headers=None, timeout=None):
        url = self.prefix + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        hdrs = dict(headers or {})
        if token is not None:
            hdrs["Authorization"] = f"Bearer {token}"
        if key is not None:
            hdrs["Idempotency-Key"] = key
        data = None
        if raw is not None:
            data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        to = self.timeout if timeout is None else timeout
        self.close()
        self.conn = http.client.HTTPConnection(self.host, self.port, timeout=to)
        started = time.monotonic()
        try:
            self.conn.request(method, url, body=data, headers=hdrs)
            resp = self.conn.getresponse()
            payload = resp.read()
            status = resp.status
        except socket.timeout:
            self.close()
            raise Failure(f"{method} {path}: no response within {to:g}s")
        except (http.client.HTTPException, OSError) as exc:
            self.close()
            raise Failure(f"{method} {path}: connection failed: {type(exc).__name__}: {exc}")
        elapsed = time.monotonic() - started
        self.close()
        r = Resp(status, payload, elapsed)
        self.last = r
        return r

    def get(self, path, token=None, **kw):
        return self.request("GET", path, token=token, **kw)

    def post(self, path, token=None, body=None, key=None, **kw):
        return self.request("POST", path, token=token, body=body, key=key, **kw)


def expect_status(r, status, what=""):
    if r.status != status:
        fail(f"{what}: status {r.status}, expected {status}; body={r.raw[:300]!r}")


def expect_error(r, status, code):
    if r.status != status:
        fail(f"status {r.status}, expected {status} ({code}); body={r.raw[:300]!r}")
    b = r.body
    if not isinstance(b, dict) or set(b.keys()) != {"error"}:
        fail(f"error envelope must be {{'error': ...}}, got {r.raw[:300]!r}")
    err = b["error"]
    if not isinstance(err, dict) or set(err.keys()) != {"code", "message"}:
        fail(f"error object must have code and message only, got {err!r}")
    if err["code"] != code:
        fail(f"error code {err['code']!r}, expected {code!r}")
    if not isinstance(err["message"], str) or not err["message"]:
        fail(f"error message must be a non-empty string, got {err['message']!r}")


TEAM_TOKENS = {"t1": "team-token-1", "t2": "team-token-2", "t3": "team-token-3"}
OPS = "ops-token-0"
FEED = "feed-token-0"
SCANNER = "scanner-token-0"
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]


def base_body(teams=None, deployments=None):
    if teams == "default":
        teams = [{"team_id": k, "token": v} for k, v in TEAM_TOKENS.items()]
    elif teams is None:
        teams = [{"team_id": k, "token": v} for k, v in TEAM_TOKENS.items()]
    if deployments is None:
        deployments = [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": list(ALL_DAYS)},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": list(ALL_DAYS)},
            {"deployment_id": "d3", "team_id": "t1", "criticality": 5, "windows": list(ALL_DAYS)},
        ]
    return {"teams": teams, "deployments": deployments,
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


def reset_body(c, body=None, expect=204):
    r = c.post("/_test/reset", body=body if body is not None else base_body(), timeout=10.0)
    if expect is not None:
        expect_status(r, expect, "reset")
    return r


def reset_base(c, deployments=None, teams=None):
    body = base_body(teams=teams, deployments=deployments)
    reset_body(c, body, 204)
    return body


class Keys:
    def __init__(self, tag="k"):
        self.tag = tag
        self.n = 0

    def __call__(self, suffix=""):
        self.n += 1
        return f"{self.tag}-{self.n}{suffix}"


def release(c, k, pkg, ver, day, token=FEED, expect=201):
    r = c.post("/releases", token=token,
               body={"package": pkg, "version": ver, "day": day}, key=k())
    if expect is not None:
        expect_status(r, expect, f"release {pkg} {ver}")
    return r


def advisory(c, k, aid, pkg, ranges, sev, like, day, token=FEED, expect=201):
    r = c.post("/advisories", token=token, body={
        "advisory_id": aid, "package": pkg, "ranges": ranges,
        "severity": sev, "likelihood": like, "day": day}, key=k())
    if expect is not None:
        expect_status(r, expect, f"advisory {aid}")
    return r


def rng(intro, fixed):
    return {"introduced": intro, "fixed": fixed}


def scan(c, k, dep, day, packages, token=SCANNER, expect=200):
    body = {"day": day, "packages": [{"package": p, "version": v} for p, v in packages]}
    r = c.post(f"/deployments/{dep}/scans", token=token, body=body, key=k())
    if expect is not None:
        expect_status(r, expect, f"scan {dep}")
    return r


def exposures(c, token=OPS, **params):
    r = c.get("/exposures", token=token, params=params or None)
    expect_status(r, 200, "GET /exposures")
    b = r.body
    if not isinstance(b, dict) or not isinstance(b.get("exposures"), list) or \
            not isinstance(b.get("has_more"), bool):
        fail(f"bad exposures page: {r.raw[:300]!r}")
    return b


def summary(c, token=OPS):
    r = c.get("/summary", token=token)
    expect_status(r, 200, "GET /summary")
    return r.body


def deployment(c, dep, token=OPS):
    r = c.get(f"/deployments/{dep}", token=token)
    expect_status(r, 200, f"GET deployment {dep}")
    return r.body.get("deployment")


def exposure_map(c, token=OPS, **params):
    return {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(c, token, **params)["exposures"]}


# ---- stage-2 helpers ----------------------------------------------------------------

ECOSYSTEMS = ("plain", "wren", "heron", "crane")


def eco_release(c, k, eco, pkg, ver, day, token=FEED, expect=201, explicit=False):
    body = {"package": pkg, "version": ver, "day": day}
    if eco != "plain" or explicit:
        body["ecosystem"] = eco
    r = c.post("/releases", token=token, body=body, key=k())
    if expect is not None:
        expect_status(r, expect, f"release {eco}/{pkg} {ver}")
    return r


def eco_advisory(c, k, aid, eco, pkg, ranges, sev, like, day, token=FEED, expect=201,
                 explicit=False):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": sev, "likelihood": like, "day": day}
    if eco != "plain" or explicit:
        body["ecosystem"] = eco
    r = c.post("/advisories", token=token, body=body, key=k())
    if expect is not None:
        expect_status(r, expect, f"advisory {aid} {eco}/{pkg}")
    return r


def eco_scan(c, k, dep, day, packages, token=SCANNER, expect=200):
    entries = []
    for item in packages:
        eco, pkg, ver = item
        entry = {"package": pkg, "version": ver}
        if eco != "plain":
            entry["ecosystem"] = eco
        entries.append(entry)
    r = c.post(f"/deployments/{dep}/scans", token=token,
               body={"day": day, "packages": entries}, key=k())
    if expect is not None:
        expect_status(r, expect, f"scan {dep}")
    return r


def eco_plan(c, k, day, slots, token=OPS, expect=201):
    r = c.post("/plans", token=token, body={"day": day, "slots": slots}, key=k())
    if expect is not None:
        expect_status(r, expect, f"plan day {day}")
    return r
