"""heavy: process-group shutdown, signal handling and label-scoped container cleanup."""
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
import uuid

import pytest

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "heavy"
IMAGE = "python:3.12-alpine"


def env_for(tmp_path) -> dict:
    return {**os.environ, "FACTORY_HOME": str(tmp_path / "home")}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                         check=False).stdout.strip()
    return bool(out) and not out.startswith("Z")


def wait_for_file(path: pathlib.Path, seconds: float = 10) -> str:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} was not written")


def gone(pid: int, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_exit_code_and_token_are_passed_through(tmp_path):
    out = tmp_path / "token"
    proc = subprocess.run([sys.executable, str(TOOL), "--", "sh", "-c",
                           f'echo "$FACTORY_HEAVY_TOKEN" > {out}; exit 7'],
                          env=env_for(tmp_path), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 7
    assert len(out.read_text().strip()) == 12


def test_timeout_kills_grandchildren(tmp_path):
    pidfile = tmp_path / "grandchild"
    start = time.monotonic()
    proc = subprocess.run([sys.executable, str(TOOL), "--timeout", "1", "--", "sh", "-c",
                           f"sleep 300 & echo $! > {pidfile}; wait"],
                          env=env_for(tmp_path), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 124, proc.stderr
    assert time.monotonic() - start < 30
    assert gone(int(pidfile.read_text()))


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_signal_to_heavy_stops_the_command(tmp_path, sig):
    pidfile = tmp_path / "child"
    heavy = subprocess.Popen([sys.executable, str(TOOL), "--", "sh", "-c",
                              f"echo $$ > {pidfile}; sleep 300 & wait"],
                             env=env_for(tmp_path), stderr=subprocess.PIPE, text=True)
    child = int(wait_for_file(pidfile))
    heavy.send_signal(sig)
    assert heavy.wait(timeout=30) == 128 + sig
    assert gone(child)
    # The lock was released: a second run starts at once.
    again = subprocess.run([sys.executable, str(TOOL), "--wait", "0", "--", "true"],
                           env=env_for(tmp_path), capture_output=True, timeout=30)
    assert again.returncode == 0


def test_busy_lock_gives_75(tmp_path):
    pidfile = tmp_path / "child"
    first = subprocess.Popen([sys.executable, str(TOOL), "--", "sh", "-c",
                              f"echo $$ > {pidfile}; sleep 30"], env=env_for(tmp_path))
    try:
        wait_for_file(pidfile)
        second = subprocess.run([sys.executable, str(TOOL), "--wait", "0", "--", "true"],
                                env=env_for(tmp_path), capture_output=True, timeout=30)
        assert second.returncode == 75
    finally:
        first.terminate()
        first.wait(timeout=30)


def docker_ready() -> str | None:
    if not shutil.which("docker"):
        return "docker not installed"
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        return "docker daemon not reachable"
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True,
                      check=False).returncode != 0:
        return f"{IMAGE} not present locally"
    return None


def container_exists(name: str) -> bool:
    return subprocess.run(["docker", "inspect", name], capture_output=True,
                          check=False).returncode == 0


@pytest.mark.skipif(docker_ready() is not None, reason=docker_ready() or "")
def test_timeout_removes_only_its_labelled_containers(tmp_path):
    suffix = uuid.uuid4().hex[:8]
    mine, other = f"factory-heavy-test-mine-{suffix}", f"factory-heavy-test-other-{suffix}"
    started = tmp_path / "started"
    script = (f'docker run -d --name {mine} --label factory.heavy="$FACTORY_HEAVY_TOKEN" '
              f'{IMAGE} sleep 300 >/dev/null && touch {started}; sleep 300')
    heavy = subprocess.Popen([sys.executable, str(TOOL), "--timeout", "8", "--", "sh", "-c", script],
                             env=env_for(tmp_path), stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 30
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert started.exists(), "labelled container did not start"
        # Another seat starts an unlabelled container while heavy is running.
        subprocess.run(["docker", "run", "-d", "--name", other, IMAGE, "sleep", "300"],
                       capture_output=True, check=True)
        assert heavy.wait(timeout=90) == 124
        assert not container_exists(mine)
        assert container_exists(other)
    finally:
        heavy.kill()
        subprocess.run(["docker", "rm", "-f", mine, other], capture_output=True, check=False)
