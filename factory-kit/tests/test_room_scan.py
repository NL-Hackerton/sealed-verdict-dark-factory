"""room-scan on temporary files. Fake secrets are assembled at runtime so that this source file
itself contains no credential-shaped literals."""
import json
import pathlib
import random
import string
import subprocess
import sys

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "room-scan"
sys.path.insert(0, str(KIT / "factory"))

from checks import room_scan  # noqa: E402

RNG = random.Random(7)


def rand(n: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(RNG.choice(alphabet) for _ in range(n))


FAKE = {
    "anthropic": "sk-" + "ant-" + "api03-" + rand(40),
    "openai": "sk-" + "proj-" + rand(40),
    "band": "band" + "_u_" + rand(32),
    "github": "gh" + "p_" + rand(36),
    "github_pat": "github" + "_pat_" + rand(60, string.ascii_letters + string.digits + "_"),
    "slack": "xo" + "xb-" + rand(12, string.digits) + "-" + rand(24),
    "aws": "AK" + "IA" + rand(16, string.ascii_uppercase + string.digits),
    "jwt": "ey" + "J" + rand(20) + ".ey" + "J" + rand(30) + "." + rand(43),
    "hex": rand(40, "0123456789abcdef"),
    "bearer_value": rand(48),
}
PEM = ("-----BEGIN " + "RSA PRIVATE KEY-----\n" + rand(64) + "\n" + rand(64) + "\n"
       "-----END " + "RSA PRIVATE KEY-----")


def run(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True,
                          text=True, check=False)


def room(tmp_path) -> pathlib.Path:
    messages = [
        {"senderName": "builder", "messageType": "text", "content": "plain progress note, 42 tests"},
        {"senderName": "lead", "messageType": "text", "content": f"use {FAKE['anthropic']} now"},
        {"senderName": "verifier", "messageType": "tool_call",
         "content": f"curl -H 'Authorization: Bearer {FAKE['bearer_value']}' http://svc/x"},
        {"senderName": "auditor", "messageType": "text", "content": f"pem:\n{PEM}\nend"},
        {"senderName": "builder", "messageType": "tool_result",
         "content": {"api_key": FAKE["hex"], "token_count": "12345", "notes": FAKE["jwt"]}},
        {"senderName": "lead", "messageType": "text",
         "content": f"{FAKE['openai']} {FAKE['band']} {FAKE['github']} {FAKE['github_pat']} "
                    f"{FAKE['slack']} {FAKE['aws']}"},
    ]
    path = tmp_path / "room.json"
    path.write_text(json.dumps({"messages": messages}))
    return path


def test_json_room_findings_and_redaction(tmp_path):
    src = room(tmp_path)
    out = tmp_path / "clean" / "room.json"
    proc = run(src, "--redact", out)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    text = proc.stdout
    for kind in ("Anthropic API key", "Bearer token", "PEM private key", "JWT", "sk- API key",
                 "BAND user token", "GitHub token", "GitHub fine-grained token", "Slack token",
                 "AWS access key id"):
        assert kind in text, kind
    assert f"{src}:$.messages[1].content: Anthropic API key: sk-a...[" in text
    assert "$.messages[4].content.api_key: secret in key-like field: api_key=" in text
    assert "token_count" not in text
    assert "$.messages[3].content@2:1: PEM private key: -----BEGIN RSA PRIVATE KEY-----" in text
    for secret in (*FAKE.values(), PEM):
        assert secret not in text, "preview leaked a full secret"
    redacted = out.read_text()
    for secret in FAKE.values():
        assert secret not in redacted
    assert "PRIVATE KEY" not in redacted
    data = json.loads(redacted)
    assert data["messages"][0]["content"] == "plain progress note, 42 tests"
    assert data["messages"][2]["content"].startswith("curl -H 'Authorization: Bearer [REDACTED]'")
    assert data["messages"][4]["content"]["token_count"] == "12345"
    assert run(out).returncode == 0


def test_text_file_locations_and_key_assignments(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("first line\n"
                    f"export SERVICE_SECRET={FAKE['hex']}\n"
                    "password = correct-horse-battery\n"
                    f"   client token: {FAKE['github']}\n")
    proc = run(path, "--redact", tmp_path / "notes.redacted")
    assert proc.returncode == 1
    assert f"{path}:2:23: secret assigned to key-like name: SERVICE_SECRET=" in proc.stdout
    assert f"{path}:4:18: GitHub token:" in proc.stdout
    assert "correct-horse" not in proc.stdout
    redacted = (tmp_path / "notes.redacted").read_text()
    assert "SERVICE_SECRET=[REDACTED]" in redacted
    assert "password = correct-horse-battery" in redacted


def test_clean_file_and_usage_errors(tmp_path):
    clean = tmp_path / "clean.json"
    clean.write_text(json.dumps([{"content": "sk-short", "id": "0123456789abcdef0123456789abcdef"}]))
    assert run(clean).returncode == 0
    assert run(tmp_path / "missing.json").returncode == 3
    assert run(clean, clean, "--redact", tmp_path / "x").returncode == 3
    assert run(clean, "--redact", clean).returncode == 3


def test_entropy_gate():
    assert room_scan.high_entropy(FAKE["hex"])
    assert room_scan.high_entropy(rand(32))
    assert not room_scan.high_entropy("replace-with-your-own-token")
    assert not room_scan.high_entropy("1234567890123456789012")


def test_secrets_dir_literal_matches_in_a_tree(tmp_path):
    hive = "hv-" + rand(30)
    tree = tmp_path / "repo"
    secrets = tree / "secrets"               # inside the tree: must not report itself
    secrets.mkdir(parents=True)
    (secrets / "provider-key").write_text(f"  {hive}\n")
    (secrets / "short").write_text("123\n")
    (secrets / "nested").mkdir()
    (tree / "sub").mkdir()
    (tree / "sub" / "notes.md").write_text(f"intro\nrun with {hive} please\n")
    (tree / "room.json").write_text(json.dumps({"messages": [{"content": f"key={hive}"}]}))
    for skipped in (".git", "node_modules"):
        (tree / skipped).mkdir()
        (tree / skipped / "config").write_text(hive)
    (tree / "blob.bin").write_bytes(b"\0\1" + hive.encode())
    (tree / "big.txt").write_text(hive + "x" * (5 * 1024 * 1024))
    proc = run(tree, "--secrets-dir", secrets)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    out = proc.stdout + proc.stderr
    assert hive not in out
    assert f"{tree / 'sub' / 'notes.md'}:2:10: known secret: matches secrets file 'provider-key'" in out
    assert f"{tree / 'room.json'}:$.messages[0].content: known secret: matches secrets file 'provider-key'" in out
    assert "ignoring secrets file 'short'" in proc.stderr
    for path in (".git", "node_modules", "blob.bin", "big.txt", "secrets/"):
        assert f"{tree}/{path}" not in proc.stdout, path
    assert "2 binary or oversized file(s) skipped" in proc.stdout
    assert "in 2 file(s)" in proc.stdout
    assert run(tree).returncode == 0          # without the secrets dir the value looks harmless


def test_secrets_dir_redaction(tmp_path):
    hive = "hv-" + rand(30)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "provider-key").write_text(hive)
    room_file = tmp_path / "room.json"
    room_file.write_text(json.dumps([{"content": f"use {hive} now"}]))
    out = tmp_path / "out.json"
    assert run(room_file, "--secrets-dir", secrets, "--redact", out).returncode == 1
    assert json.loads(out.read_text())[0]["content"] == "use [REDACTED] now"
    assert run(room_file, "--secrets-dir", tmp_path / "absent").returncode == 3
    assert run(tmp_path, "--redact", out).returncode == 3     # --redact needs one file
