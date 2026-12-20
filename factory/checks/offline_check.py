"""Build a stage folder's image and prove the service starts healthy with no network.

The image is built with ``docker build`` (network allowed unless ``--no-network-build``),
then started with ``docker run --network none --cpus 2 --memory 3g -e PORT=<port>``. The
container has a loopback interface only, so the health path is probed from inside the
container's own network namespace: first with a client already in the image (python3,
python, curl, wget, node), otherwise from a throwaway sidecar container that joins the
namespace (``--network container:<name>``). Without ``--keep`` the container and the image
are always removed.

``--keep`` is for browsing the built service: a ``--network none`` container cannot publish a
port, so the service runs on a dedicated ``docker network create --internal`` network (still
no outbound access), and after it is healthy a small relay container on both that network
and the default bridge publishes it on ``127.0.0.1:<free port>``. The tool prints
``URL=...`` and ``CONTAINER=...`` and leaves everything running until
``offline-check --stop <container>``. (Docker does not publish ports of containers on an
internal network, which is why the relay exists.)

Exit codes: 0 healthy, 1 build failed, 2 start or health failed, 3 usage/environment error
(including a --keep service that was healthy but could not be published).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from .cli import USAGE_ERROR, Parser, fail_usage

HEALTHY, BUILD_FAILED, START_FAILED = 0, 1, 2
CPUS = "2"
MEMORY = "3g"
DEFAULT_PORT = 8080
DEFAULT_HEALTH = "/health"
DEFAULT_PORT_ENV = "PORT"
DEFAULT_PROBE_IMAGE = "python:3.12-alpine"
POLL_INTERVAL = 0.5
PROBE_TIMEOUT = 15.0
MARKER = re.compile(r"PROBE (\d{3}|ERR\b.*)")
LABEL = "factory.offline-check"
HEAVY_LABEL = "factory.heavy"      # set when run under factory/bin/heavy, which removes these

# TCP relay run in a sidecar for --keep: argv is target host, target port, listen port.
RELAY = (
    "import asyncio,sys\n"
    "host,port,listen=sys.argv[1],int(sys.argv[2]),int(sys.argv[3])\n"
    "async def pipe(r,w):\n"
    "    try:\n"
    "        while data:=await r.read(65536):\n"
    "            w.write(data); await w.drain()\n"
    "    except Exception: pass\n"
    "    finally: w.close()\n"
    "async def handle(cr,cw):\n"
    "    try: sr,sw=await asyncio.open_connection(host,port)\n"
    "    except Exception:\n"
    "        cw.close(); return\n"
    "    await asyncio.gather(pipe(cr,sw),pipe(sr,cw))\n"
    "async def main():\n"
    "    s=await asyncio.start_server(handle,'0.0.0.0',listen)\n"
    "    async with s: await s.serve_forever()\n"
    "asyncio.run(main())\n"
)

PY_PROBE = (
    "import sys,urllib.request,urllib.error\n"
    "o=urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
    "try:\n"
    "    r=o.open(sys.argv[1],timeout=3); print('PROBE',r.status)\n"
    "except urllib.error.HTTPError as e: print('PROBE',e.code)\n"
    "except Exception as e: print('PROBE ERR',type(e).__name__)\n"
)
NODE_PROBE = (
    "require('http').get(process.argv[1],{timeout:3000},"
    "r=>{console.log('PROBE '+r.statusCode);process.exit(0)})"
    ".on('error',e=>{console.log('PROBE ERR '+(e.code||e.message));process.exit(0)})"
)


def probe_commands(url: str) -> list[tuple[str, list[str]]]:
    """Health clients tried inside the service container, in order. No shell is involved:
    the URL is passed as a separate argument."""
    return [
        ("python3", ["python3", "-c", PY_PROBE, url]),
        ("python", ["python", "-c", PY_PROBE, url]),
        ("curl", ["curl", "-s", "--noproxy", "*", "-o", "/dev/null", "--max-time", "3",
                  "-w", "PROBE %{http_code}\n", url]),
        ("wget", ["wget", "-q", "-S", "-T", "3", "-O", "/dev/null", url]),
        ("node", ["node", "-e", NODE_PROBE, url]),
    ]


def parse_probe(name: str, proc: subprocess.CompletedProcess) -> str | None:
    """'200'-style status, 'ERR ...', or None when the client is not usable."""
    text = (proc.stdout or "") + (proc.stderr or "")
    if re.search(r"executable file not found|no such file or directory", text, re.IGNORECASE):
        return None
    if name == "wget":
        statuses = re.findall(r"HTTP/[\d.]+ (\d{3})", text)
        if statuses:
            return statuses[-1]
        return None if proc.returncode in (126, 127) else "ERR no response"
    match = MARKER.search(text)
    if not match:
        return None
    value = match.group(1)
    if value == "000":   # curl: no HTTP response
        return "ERR no response"
    return value


class Docker:
    """Thin wrapper over the docker CLI."""

    def __init__(self) -> None:
        self.exe = shutil.which("docker")

    def run(self, args: list[str], timeout: float) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.exe or "docker", *args], capture_output=True, text=True,
                                  timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return subprocess.CompletedProcess(exc.cmd, 124, out, f"timed out after {timeout:.0f}s")

    def available(self) -> str | None:
        """None when the daemon answers, else the reason it does not."""
        if not self.exe:
            return "docker is not installed or not on PATH"
        proc = self.run(["info", "--format", "{{.ServerVersion}}"], 30)
        if proc.returncode != 0:
            return f"docker daemon is not reachable: {proc.stderr.strip()[:300]}"
        return None

    def state(self, container: str) -> tuple[bool, int | None]:
        """(running, exit code)."""
        proc = self.run(["inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", container], 30)
        if proc.returncode != 0:
            return False, None
        running, _, code = proc.stdout.strip().partition(" ")
        return running == "true", int(code) if code.lstrip("-").isdigit() else None

    def logs(self, container: str, tail: int) -> str:
        proc = self.run(["logs", "--tail", str(tail), container], 30)
        return (proc.stdout or "") + (proc.stderr or "")


def find_run_config(stage: pathlib.Path) -> dict:
    """The ``service`` block of plan/run.json in the stage folder's repository, if any."""
    for parent in [stage, *stage.parents][:4]:
        candidate = parent / "plan" / "run.json"
        if candidate.is_file():
            try:
                service = json.loads(candidate.read_text()).get("service") or {}
            except (OSError, ValueError, AttributeError):
                return {}
            return service if isinstance(service, dict) else {}
    return {}


def tail_lines(text: str, count: int) -> str:
    return "\n".join(text.rstrip().splitlines()[-count:])


class Check:
    """One offline check run; holds what must be cleaned up."""

    def __init__(self, args, docker: Docker) -> None:
        self.args = args
        self.docker = docker
        self.token = uuid.uuid4().hex[:12]
        self.image, self.container, self.network, self.relay = resource_names(self.token)
        self.container_id = ""
        self.image_built = False
        self.container_started = False
        self.network_created = False
        self.relay_started = False
        self.kept = False
        self.labels = ["--label", f"{LABEL}={self.token}"]
        heavy = os.environ.get("FACTORY_HEAVY_TOKEN", "")
        if re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", heavy):
            self.labels += ["--label", f"{HEAVY_LABEL}={heavy}"]
        self.report: dict = {"stage": str(args.stage), "image": self.image,
                             "container": self.container}

    def say(self, message: str) -> None:
        print(f"offline-check: {message}", flush=True)

    def build(self) -> bool:
        stage = self.args.stage
        dockerfile = stage / "Dockerfile"
        if not dockerfile.is_file():
            self.say(f"BUILD FAILED: no Dockerfile in {stage}")
            self.report["build"] = {"ok": False, "error": "no Dockerfile"}
            return False
        cmd = ["build", "--progress=plain", "-t", self.image]
        if self.args.no_network_build:
            cmd += ["--network", "none"]
        cmd.append(str(stage))
        self.say(f"building {stage} as {self.image}"
                 + (" (no network)" if self.args.no_network_build else ""))
        start = time.monotonic()
        proc = self.docker.run(cmd, self.args.build_timeout)
        elapsed = round(time.monotonic() - start, 1)
        self.image_built = True   # a partial build may still leave a tag; rmi -f is harmless
        output = (proc.stdout or "") + (proc.stderr or "")
        self.report["build"] = {"ok": proc.returncode == 0, "seconds": elapsed}
        if proc.returncode != 0:
            self.report["build"]["log_tail"] = tail_lines(output, self.args.log_lines)
            self.say(f"BUILD FAILED after {elapsed}s (exit {proc.returncode})")
            print(tail_lines(output, self.args.log_lines))
            return False
        self.say(f"build ok in {elapsed}s")
        return True

    def start(self) -> bool:
        network = "none"
        if self.args.keep:
            # A --network none container cannot publish a port, so --keep uses a dedicated
            # internal network instead: it has no route outside the host's containers either.
            proc = self.docker.run(["network", "create", "--internal",
                                    *self.labels, self.network], 60)
            if proc.returncode != 0:
                self.say(f"START FAILED: could not create network {self.network}: "
                         f"{proc.stderr.strip()}")
                return False
            self.network_created = True
            network = self.network
        cmd = ["run", "-d", "--name", self.container, "--network", network,
               *self.labels, "--cpus", CPUS, "--memory", MEMORY,
               "-e", f"{self.args.port_env}={self.args.port}", self.image]
        self.say(f"starting {self.container} (--network {network} --cpus {CPUS} "
                 f"--memory {MEMORY} {self.args.port_env}={self.args.port})")
        proc = self.docker.run(cmd, 120)
        self.container_started = True   # docker may create the container even when run fails
        if proc.returncode != 0:
            self.say(f"START FAILED: docker run exited {proc.returncode}")
            print(proc.stderr.strip())
            self.report["start"] = {"ok": False, "error": proc.stderr.strip()[-2000:]}
            return False
        self.container_id = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
        return True

    def probe_once(self, url: str, chosen: list) -> str | None:
        """One health probe. ``chosen`` caches the working client between calls."""
        if chosen:
            name, argv, sidecar = chosen[0]
            return parse_probe(name, self.exec_probe(argv, sidecar))
        for name, argv in probe_commands(url):
            result = parse_probe(name, self.exec_probe(argv, False))
            if result is not None:
                chosen.append((name, argv, False))
                self.report["probe"] = name
                return result
        argv = ["python3", "-c", PY_PROBE, url]
        result = parse_probe("python3", self.exec_probe(argv, True))
        if result is not None:
            chosen.append(("python3", argv, True))
            self.report["probe"] = f"sidecar {self.args.probe_image}"
        return result

    def exec_probe(self, argv: list[str], sidecar: bool) -> subprocess.CompletedProcess:
        if sidecar:
            return self.docker.run(["run", "--rm", *self.labels,
                                    "--network", f"container:{self.container}",
                                    self.args.probe_image, *argv], 120)
        return self.docker.run(["exec", self.container, *argv], PROBE_TIMEOUT)

    def healthy(self, status: str | None) -> bool:
        if status is None or status.startswith("ERR"):
            return False
        if self.args.health is None:     # no health path configured: any HTTP answer counts
            return True
        return 200 <= int(status) < 300

    def wait(self) -> bool:
        path = self.args.health if self.args.health is not None else "/"
        url = f"http://127.0.0.1:{self.args.port}{path}"
        self.say(f"polling GET {path} on port {self.args.port} inside the container "
                 f"(timeout {self.args.timeout:.0f}s)")
        start = time.monotonic()
        deadline = start + self.args.timeout
        chosen: list = []
        last = "no response"
        while time.monotonic() < deadline:
            running, code = self.docker.state(self.container)
            if not running:
                return self.fail(f"container exited (code {code}) before becoming healthy", start)
            status = self.probe_once(url, chosen)
            if status is None:
                last = "no HTTP client available (in-container or sidecar)"
            else:
                last = status
                if self.healthy(status):
                    elapsed = round(time.monotonic() - start, 2)
                    self.report["health"] = {"ok": True, "path": path, "status": int(status),
                                             "startup_seconds": elapsed,
                                             "probe": self.report.get("probe")}
                    where = "on an internal network" if self.args.keep else "with no network"
                    self.say(f"HEALTHY: GET {path} -> {status} after {elapsed}s "
                             f"{where} (probe: {self.report.get('probe')})")
                    return True
            time.sleep(POLL_INTERVAL)
        return self.fail(f"not healthy within {self.args.timeout:.0f}s (last: {last})", start)

    def fail(self, reason: str, start: float) -> bool:
        logs = tail_lines(self.docker.logs(self.container, self.args.log_lines), self.args.log_lines)
        self.report["health"] = {"ok": False, "reason": reason,
                                 "seconds": round(time.monotonic() - start, 2), "log_tail": logs}
        self.say(f"START/HEALTH FAILED: {reason}")
        print(f"--- last {self.args.log_lines} log lines of {self.container} ---")
        print(logs or "(no output)")
        return False

    def publish(self) -> bool:
        """Expose the kept service on a host loopback port through a relay container that sits
        on the default bridge (with the published port) and on the service's internal network."""
        port = self.args.port
        proc = self.docker.run(["run", "-d", "--name", self.relay, *self.labels,
                                "-p", f"127.0.0.1::{port}", self.args.probe_image,
                                "python3", "-c", RELAY, self.container, str(port), str(port)], 300)
        self.relay_started = True
        if proc.returncode != 0:
            self.say(f"PUBLISH FAILED: relay did not start: {proc.stderr.strip()}")
            return False
        proc = self.docker.run(["network", "connect", self.network, self.relay], 60)
        if proc.returncode != 0:
            self.say(f"PUBLISH FAILED: could not attach relay: {proc.stderr.strip()}")
            return False
        proc = self.docker.run(["port", self.relay, f"{port}/tcp"], 30)
        match = re.search(r"127\.0\.0\.1:(\d+)", proc.stdout or "")
        if not match:
            self.say(f"PUBLISH FAILED: no published port ({(proc.stdout + proc.stderr).strip()})")
            return False
        base = f"http://127.0.0.1:{match.group(1)}"
        path = self.args.health if self.args.health is not None else "/"
        deadline = time.monotonic() + 20
        last = "no response"
        while time.monotonic() < deadline:
            status = host_get(base + path)
            last = status
            if self.healthy(status):
                self.kept = True
                self.report["kept"] = {"url": base, "container_id": self.container_id,
                                       "relay": self.relay, "network": self.network}
                self.say(f"kept running; stop with: offline-check --stop {self.container_id}")
                print(f"URL={base}")
                print(f"CONTAINER={self.container_id}")
                return True
            time.sleep(POLL_INTERVAL)
        self.say(f"PUBLISH FAILED: {base}{path} not reachable from the host (last: {last})")
        return False

    def cleanup(self) -> None:
        if self.kept:
            return
        remove_resources(self.docker, self.token,
                         containers=[self.relay] * self.relay_started
                         + [self.container] * self.container_started,
                         network=self.network_created, image=self.image_built)
        self.say("removed container and image")

    def execute(self) -> int:
        try:
            if not self.build():
                code = BUILD_FAILED
            elif not self.start() or not self.wait():
                code = START_FAILED
            elif self.args.keep and not self.publish():
                code = USAGE_ERROR
            else:
                code = HEALTHY
        finally:
            self.cleanup()
        self.report["exit_code"] = code
        return code


def resource_names(token: str) -> tuple[str, str, str, str]:
    """(image, container, network, relay) names derived from one run token."""
    base = f"factory-offline-{token}"
    return f"factory-offline-check:{token}", base, base, f"{base}-relay"


def remove_resources(docker: Docker, token: str, containers: list[str], network: bool,
                     image: bool) -> None:
    image_name, _, network_name, _ = resource_names(token)
    if containers:
        docker.run(["rm", "-f", *containers], 60)
    if network:
        docker.run(["network", "rm", network_name], 60)
    if image:
        docker.run(["rmi", "-f", image_name], 120)


def host_get(url: str) -> str:
    """Status code of a GET from the host as text, or 'ERR <reason>'."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=3) as resp:
            return str(resp.status)
    except urllib.error.HTTPError as exc:
        return str(exc.code)
    except (OSError, ValueError) as exc:
        return f"ERR {type(exc).__name__}"


def stop(docker: Docker, container: str) -> int:
    """Remove everything a --keep run left behind, found through the container's label."""
    proc = docker.run(["inspect", "-f", f'{{{{index .Config.Labels "{LABEL}"}}}}', container], 30)
    token = proc.stdout.strip() if proc.returncode == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{12}", token):
        return fail_usage(f"{container} is not a container started by offline-check")
    listed = docker.run(["ps", "-aq", "--filter", f"label={LABEL}={token}"], 30)
    remove_resources(docker, token, containers=listed.stdout.split(), network=True, image=True)
    print(f"offline-check: stopped and removed {container} with its relay, network and image")
    return 0


def parse_args(argv: list[str] | None):
    parser = Parser(
        prog="offline-check",
        usage="%(prog)s STAGE [options] | %(prog)s --stop CONTAINER",
        description="Build a stage folder's Dockerfile and check that the service becomes "
                    "healthy in a container with no network. Exit 0 healthy, 1 build failed, "
                    "2 start or health failed, 3 usage or environment error.")
    parser.add_argument("stage", type=pathlib.Path, nargs="?",
                        help="stage folder containing a Dockerfile")
    parser.add_argument("--port", type=int, help="port the service listens on "
                        f"(default: plan/run.json service.port, else {DEFAULT_PORT})")
    parser.add_argument("--health", help="health path that must answer 2xx (default: "
                        f"plan/run.json service.health, else {DEFAULT_HEALTH}); an empty value "
                        "accepts any HTTP answer on /")
    parser.add_argument("--port-env", help="environment variable carrying the port "
                        f"(default: plan/run.json service.port_env, else {DEFAULT_PORT_ENV})")
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="seconds to wait for health after start (default 60)")
    parser.add_argument("--build-timeout", type=float, default=1800.0,
                        help="seconds allowed for docker build (default 1800)")
    parser.add_argument("--no-network-build", action="store_true",
                        help="build with --network none as well")
    parser.add_argument("--probe-image", default=DEFAULT_PROBE_IMAGE,
                        help="image for the sidecar probe when the service image has no HTTP "
                             f"client (default {DEFAULT_PROBE_IMAGE})")
    parser.add_argument("--log-lines", type=int, default=60,
                        help="log lines shown on failure (default 60)")
    parser.add_argument("--report", type=pathlib.Path, help="write a JSON report to this file")
    parser.add_argument("--keep", action="store_true",
                        help="after a healthy check, keep the service running on an internal "
                             "network (no outbound access), publish it on a host loopback port "
                             "through a relay, and print URL=... and CONTAINER=... lines")
    parser.add_argument("--stop", metavar="CONTAINER",
                        help="remove a service kept by --keep, with its relay, network and image")
    args = parser.parse_args(argv)
    if args.stop:
        if args.stage or args.keep:
            parser.error("--stop takes no stage folder and no --keep")
        return args
    if args.stage is None:
        parser.error("a stage folder is required")
    service = find_run_config(args.stage.resolve())
    if args.port is None:
        args.port = int(service.get("port") or DEFAULT_PORT)
    if args.port_env is None:
        args.port_env = str(service.get("port_env") or DEFAULT_PORT_ENV)
    if args.health is None:
        args.health = service.get("health", DEFAULT_HEALTH) if service else DEFAULT_HEALTH
    if args.health is not None:
        args.health = str(args.health).strip() or None
    if args.health is not None and not args.health.startswith("/"):
        args.health = "/" + args.health
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stop:
        docker = Docker()
        problem = docker.available()
        return fail_usage(problem) if problem else stop(docker, args.stop)
    if not args.stage.is_dir():
        return fail_usage(f"stage folder not found: {args.stage}")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.port_env):
        return fail_usage(f"invalid environment variable name: {args.port_env!r}")
    docker = Docker()
    problem = docker.available()
    if problem:
        return fail_usage(problem)
    check = Check(args, docker)
    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(START_FAILED))
    try:
        code = check.execute()
    finally:
        signal.signal(signal.SIGTERM, previous)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(check.report, indent=2) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
