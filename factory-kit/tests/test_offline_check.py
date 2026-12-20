"""offline-check builds real images; skipped when docker or the base image is unavailable."""
import pathlib
import shutil
import subprocess
import sys
import urllib.request

import pytest

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "offline-check"
sys.path.insert(0, str(KIT / "factory"))

from checks import offline_check  # noqa: E402

BASE_IMAGE = "python:3.12-alpine"

SERVER = '''\
import http.server, os

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code = 200 if self.path == "/health" else 404
        body = b'{"status": "ok"}' if code == 200 else b"{}"
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

http.server.ThreadingHTTPServer(("0.0.0.0", int(os.environ["PORT"])), Handler).serve_forever()
'''


def docker_ready() -> str | None:
    if not shutil.which("docker"):
        return "docker not installed"
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        return "docker daemon not reachable"
    if subprocess.run(["docker", "image", "inspect", BASE_IMAGE], capture_output=True,
                      check=False).returncode != 0:
        pull = subprocess.run(["docker", "pull", BASE_IMAGE], capture_output=True, check=False)
        if pull.returncode != 0:
            return f"{BASE_IMAGE} not available"
    return None


needs_docker = pytest.mark.skipif(bool(docker_ready()), reason=docker_ready() or "")


def our_images() -> set[str]:
    out = subprocess.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}",
                          "factory-offline-check"], capture_output=True, text=True, check=False)
    return set(out.stdout.split())


def our_containers() -> set[str]:
    out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}",
                          "--filter", "name=factory-offline-"], capture_output=True, text=True,
                         check=False)
    return set(out.stdout.split())


def make_stage(root: pathlib.Path, cmd: str) -> pathlib.Path:
    stage = root / "stage-1"
    stage.mkdir()
    (stage / "server.py").write_text(SERVER)
    (stage / "Dockerfile").write_text(
        f"FROM {BASE_IMAGE}\nWORKDIR /app\nCOPY server.py .\nCMD {cmd}\n")
    return stage


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(TOOL), *args], capture_output=True, text=True, timeout=600,
                          check=False)


@needs_docker
def test_healthy_service_exits_zero_and_cleans_up(tmp_path):
    before_images, before_containers = our_images(), our_containers()
    stage = make_stage(tmp_path, '["python3", "-u", "server.py"]')
    report = tmp_path / "report.json"
    proc = run(str(stage), "--port", "8123", "--timeout", "30", "--report", str(report))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "HEALTHY" in proc.stdout
    assert '"startup_seconds"' in report.read_text()
    assert our_images() == before_images
    assert our_containers() == before_containers


@needs_docker
def test_service_that_exits_gives_two_with_logs(tmp_path):
    before_images = our_images()
    stage = make_stage(tmp_path, '["python3", "-c", "print(\'boom: missing config\'); raise SystemExit(4)"]')
    proc = run(str(stage), "--timeout", "20")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "exited (code 4)" in proc.stdout
    assert "boom: missing config" in proc.stdout
    assert our_images() == before_images


@needs_docker
def test_service_needing_network_fails_health(tmp_path):
    stage = make_stage(tmp_path, '["python3", "-c", "import urllib.request as u; '
                                 'u.urlopen(\'https://example.com\', timeout=5)"]')
    proc = run(str(stage), "--timeout", "30")
    assert proc.returncode == 2, proc.stdout + proc.stderr


@needs_docker
def test_keep_publishes_on_loopback_and_stop_removes_everything(tmp_path):
    before_images, before_containers = our_images(), our_containers()
    stage = make_stage(tmp_path, '["python3", "-u", "server.py"]')
    proc = run(str(stage), "--port", "8124", "--timeout", "30", "--keep")
    lines = dict(line.split("=", 1) for line in proc.stdout.splitlines()
                 if line.startswith(("URL=", "CONTAINER=")))
    try:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert lines["URL"].startswith("http://127.0.0.1:")
        with urllib.request.urlopen(lines["URL"] + "/health", timeout=5) as resp:
            assert resp.status == 200
        outbound = subprocess.run(
            ["docker", "exec", lines["CONTAINER"], "python3", "-c",
             "import urllib.request as u; u.urlopen('https://example.com', timeout=4)"],
            capture_output=True, text=True, check=False)
        assert outbound.returncode != 0
    finally:
        if "CONTAINER" in lines:
            stopped = run("--stop", lines["CONTAINER"])
            assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert our_images() == before_images
    assert our_containers() == before_containers
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}",
                           "--filter", "name=factory-offline-"], capture_output=True, text=True,
                          check=False)
    assert nets.stdout.strip() == ""


def test_stop_rejects_unknown_container():
    if docker_ready():
        pytest.skip(docker_ready())
    assert run("--stop", "factory-no-such-container-xyz").returncode == 3


@needs_docker
def test_build_failure_exits_one(tmp_path):
    stage = tmp_path / "stage-1"
    stage.mkdir()
    (stage / "Dockerfile").write_text(f"FROM {BASE_IMAGE}\nRUN exit 7\n")
    proc = run(str(stage), "--no-network-build")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "BUILD FAILED" in proc.stdout


def test_missing_dockerfile_is_build_failure(tmp_path):
    if docker_ready():
        pytest.skip(docker_ready())
    stage = tmp_path / "stage-1"
    stage.mkdir()
    assert run(str(stage)).returncode == 1


def test_missing_stage_folder_is_usage_error(tmp_path):
    assert run(str(tmp_path / "absent")).returncode == 3


def test_defaults_come_from_run_json(tmp_path):
    (tmp_path / "plan").mkdir()
    (tmp_path / "plan" / "run.json").write_text(
        '{"service": {"port_env": "APP_PORT", "port": 9000, "health": "ready"}}')
    stage = tmp_path / "stage-2"
    stage.mkdir()
    args = offline_check.parse_args([str(stage)])
    assert (args.port, args.port_env, args.health) == (9000, "APP_PORT", "/ready")
    args = offline_check.parse_args([str(stage), "--port", "81", "--health", ""])
    assert (args.port, args.health) == (81, None)


def test_probe_output_parsing():
    done = subprocess.CompletedProcess
    assert offline_check.parse_probe("python3", done([], 0, "PROBE 200\n", "")) == "200"
    assert offline_check.parse_probe("python3", done([], 0, "PROBE ERR URLError\n", "")).startswith("ERR")
    assert offline_check.parse_probe("curl", done([], 7, "PROBE 000\n", "")).startswith("ERR")
    missing = 'OCI runtime exec failed: exec: "curl": executable file not found in $PATH'
    assert offline_check.parse_probe("curl", done([], 127, "", missing)) is None
    assert offline_check.parse_probe("wget", done([], 0, "", "  HTTP/1.1 204 No Content\n")) == "204"
    assert offline_check.parse_probe("wget", done([], 4, "", "")).startswith("ERR")


def test_containers_carry_the_heavy_token(tmp_path, monkeypatch):
    args = offline_check.parse_args([str(tmp_path)])
    monkeypatch.setenv("FACTORY_HEAVY_TOKEN", "0123abcd4567")
    labels = offline_check.Check(args, offline_check.Docker()).labels
    assert "factory.heavy=0123abcd4567" in labels
    assert any(label.startswith("factory.offline-check=") for label in labels)
    monkeypatch.setenv("FACTORY_HEAVY_TOKEN", "bad token; rm")
    assert not any("factory.heavy" in label
                   for label in offline_check.Check(args, offline_check.Docker()).labels)
