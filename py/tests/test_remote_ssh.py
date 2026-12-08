"""Tests for SSH session detection, reverse-tunnel routing, and remote /say policy."""

from __future__ import annotations

import io
import json
import sys
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aftertone import cli, doctor, hook_run
from aftertone.remote import (
    DEFAULT_SSH_FORWARD_PORT,
    REMOTE_HEADER,
    is_ssh_session,
    resolve_remote_endpoint,
    ssh_forward_port,
)
from aftertone.sessions import save_sessions
from tts_daemon import SayJob, _apply_remote_say_policy, make_handler


def _make_fake_repo(tmp_path: Path, toml_text: str) -> Path:
    hooks_dir = tmp_path / ".cursor" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "speak_summary.toml").write_text(toml_text, encoding="utf-8")
    (tmp_path / "py").mkdir(exist_ok=True)
    (tmp_path / "py" / "speak_summary_prepare.py").write_text("# stub\n", encoding="utf-8")
    return tmp_path


class _RecordingServer:
    """Minimal mock source-machine tts_daemon HTTP server on an ephemeral localhost port."""

    def __init__(self, *, healthz_ok: bool = True, say_status: int = 202) -> None:
        self.healthz_ok = healthz_ok
        self.say_status = say_status
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/healthz" and parent.healthz_ok:
                    data = json.dumps({"ready": True}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_error(503)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(n) if n > 0 else b"{}"
                parent.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": json.loads(raw.decode("utf-8")),
                    }
                )
                resp = json.dumps({"id": "job-remote-1", "queuedAt": "2026-01-01T00:00:00Z"}).encode(
                    "utf-8"
                )
                self.send_response(parent.say_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "_RecordingServer":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class _FakeWorker:
    def __init__(self) -> None:
        self.jobs: list[SayJob] = []
        self.voice_style = "F4.json"
        self.backend = "fake"

    def providers(self) -> list[str]:
        return ["CPUExecutionProvider"]

    def enqueue(self, job: SayJob) -> None:
        self.jobs.append(job)
        if job.wait:
            job.metrics = {"took_ms": 5, "synth_ms": 2, "play_ms": 3, "first_audio_ms": 2, "total_step": job.total_step}
            job.done.set()

    def queue_depth(self) -> int:
        return len(self.jobs)

    def shutdown(self) -> None:
        return


def test_is_ssh_session_markers():
    assert not is_ssh_session({})
    assert not is_ssh_session({"SSH_CONNECTION": "   "})
    assert is_ssh_session({"SSH_CONNECTION": "10.0.0.5 52311 10.0.0.2 22"})
    assert is_ssh_session({"SSH_CLIENT": "10.0.0.5 52311 22"})
    assert is_ssh_session({"SSH_TTY": "/dev/pts/1"})


def test_ssh_forward_port_precedence_and_disable():
    assert ssh_forward_port({}, {}) == DEFAULT_SSH_FORWARD_PORT
    assert ssh_forward_port({"ssh_forward_port": 19999}, {}) == 19999
    assert ssh_forward_port({"ssh_forward_port": 19999}, {"AFTERTONE_REMOTE_PORT": "17777"}) == 17777
    assert ssh_forward_port({"ssh_forward_port": 0}, {}) is None
    assert ssh_forward_port({"ssh_forward_port": False}, {}) is None
    assert ssh_forward_port({"ssh_forward_port": 19999}, {"AFTERTONE_REMOTE_PORT": "off"}) is None
    assert ssh_forward_port({}, {"AFTERTONE_REMOTE_PORT": "0"}) is None


def test_resolve_remote_endpoint_local_default():
    res = resolve_remote_endpoint({}, {}, local_port=8765, probe=lambda _u: (False, 1))
    assert res.mode == "local"
    assert res.ssh_detected is False


def test_resolve_remote_endpoint_ssh_tunnel_active():
    probed: list[str] = []

    def fake_probe(url: str) -> tuple[bool, int]:
        probed.append(url)
        return (url == "http://127.0.0.1:18765", 2)

    res = resolve_remote_endpoint(
        {},
        {"SSH_CONNECTION": "10.0.0.5 50000 10.0.0.2 22"},
        local_port=8765,
        probe=fake_probe,
    )
    assert res.mode == "remote"
    assert res.base_url == "http://127.0.0.1:18765"
    assert res.ssh_detected is True
    assert probed == ["http://127.0.0.1:18765"]


def test_resolve_remote_endpoint_tmux_reattach_without_ssh_env():
    # Started locally (no SSH_* env in tmux pane), later reattached over SSH with RemoteForward 18765.
    res = resolve_remote_endpoint(
        {},
        {},
        local_port=8765,
        probe=lambda url: (url == "http://127.0.0.1:18765", 1),
    )
    assert res.mode == "remote"
    assert res.base_url == "http://127.0.0.1:18765"
    assert res.ssh_detected is False


def test_resolve_remote_endpoint_ssh_without_tunnel_skips_by_default():
    res = resolve_remote_endpoint(
        {},
        {"SSH_CONNECTION": "10.0.0.5 50000 10.0.0.2 22"},
        local_port=8765,
        probe=lambda _u: (False, 1),
    )
    assert res.mode == "ssh_no_tunnel"
    assert res.reason == "ssh_tunnel_unreachable"


def test_resolve_remote_endpoint_ssh_local_fallback_opt_in():
    res = resolve_remote_endpoint(
        {"ssh_allow_local_fallback": True},
        {"SSH_CONNECTION": "10.0.0.5 50000 10.0.0.2 22"},
        local_port=8765,
        probe=lambda _u: (False, 1),
    )
    assert res.mode == "local"
    assert res.ssh_detected is True


def test_resolve_remote_endpoint_same_port_only_remote_when_ssh():
    # If ssh_forward_port == local_port, a non-SSH session must NOT misclassify its local daemon as remote.
    local_res = resolve_remote_endpoint(
        {"ssh_forward_port": 8765},
        {},
        local_port=8765,
        probe=lambda _u: (True, 1),
    )
    assert local_res.mode == "local"

    ssh_res = resolve_remote_endpoint(
        {"ssh_forward_port": 8765},
        {"SSH_CLIENT": "10.0.0.5 50000 22"},
        local_port=8765,
        probe=lambda _u: (True, 1),
    )
    assert ssh_res.mode == "remote"
    assert ssh_res.base_url == "http://127.0.0.1:8765"


def test_resolve_remote_endpoint_explicit_url():
    ok_res = resolve_remote_endpoint(
        {},
        {"AFTERTONE_REMOTE_URL": "http://127.0.0.1:19000/"},
        local_port=8765,
        probe=lambda url: (url == "http://127.0.0.1:19000", 3),
    )
    assert ok_res.mode == "remote"
    assert ok_res.base_url == "http://127.0.0.1:19000"

    down_res = resolve_remote_endpoint(
        {},
        {"AFTERTONE_REMOTE_URL": "http://127.0.0.1:19000"},
        local_port=8765,
        probe=lambda _u: (False, 3),
    )
    assert down_res.mode == "ssh_no_tunnel"
    assert down_res.reason == "remote_url_unreachable"


def test_hook_run_routes_prepared_transcript_over_ssh_tunnel(tmp_path: Path, monkeypatch, capsys):
    with _RecordingServer() as srv:
        repo = _make_fake_repo(
            tmp_path,
            f"""
enabled = true
session_mode = "allowlist"
summary_mode = "tag_only"
port = 8765
ssh_forward_port = {srv.port}
lang = "en"
speed = 1.15
total_step = 4
mode = "interrupt"
""",
        )
        save_sessions(repo, {"cursor": [], "claude": [], "codex": ["sess-ssh-1"]})

        # Remote-only transcript file (only exists on the SSH host).
        transcript = tmp_path / "remote-codex.jsonl"
        transcript.write_text(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Done.\n\n<spoken_summary>Remote build passed!!</spoken_summary>",
                            }
                        ],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

        hook_payload = json.dumps(
            {
                "hook_event_name": "Stop",
                "session_id": "sess-ssh-1",
                "turn_id": "t1",
                "transcript_path": str(transcript),
            }
        ).encode("utf-8")

        ensure_called = False

        def fail_if_bootstrapped(*_args, **_kwargs):
            nonlocal ensure_called
            ensure_called = True
            raise AssertionError("_ensure_daemon must not be called for SSH tunnel sessions")

        monkeypatch.setenv("AFTERTONE_INSTALL_DIR", str(repo))
        monkeypatch.setenv("SSH_CONNECTION", "100.64.0.1 51234 100.64.0.2 22")
        monkeypatch.delenv("AFTERTONE_REMOTE_PORT", raising=False)
        monkeypatch.delenv("AFTERTONE_REMOTE_URL", raising=False)
        monkeypatch.setattr(hook_run, "_ensure_daemon", fail_if_bootstrapped)
        monkeypatch.setattr(sys, "argv", ["hook_run", "--stdin"])
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(hook_payload)))

        rc = hook_run.main()
        assert rc == 0
        assert not ensure_called
        assert capsys.readouterr().out.strip() == "{}"

        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req["path"] == "/say"
        assert req["headers"].get(REMOTE_HEADER.lower()) == "1"
        assert req["headers"].get("x-aftertone-trace")
        assert req["body"]["text"] == "Remote build passed!!"
        assert req["body"]["lang"] == "en"


def test_hook_run_ssh_without_tunnel_skips_bootstrap(tmp_path: Path, monkeypatch, capsys):
    repo = _make_fake_repo(
        tmp_path,
        """
enabled = true
summary_mode = "tag_only"
port = 8765
ssh_forward_port = 0
""",
    )
    hook_payload = json.dumps(
        {
            "hook_event_name": "Stop",
            "last_assistant_message": "<spoken_summary>Should not start headless daemon!!</spoken_summary>",
        }
    ).encode("utf-8")

    def fail_if_bootstrapped(*_args, **_kwargs):
        raise AssertionError("_ensure_daemon must not run when SSH has no tunnel")

    monkeypatch.setenv("AFTERTONE_INSTALL_DIR", str(repo))
    monkeypatch.setenv("SSH_CONNECTION", "100.64.0.1 51234 100.64.0.2 22")
    monkeypatch.delenv("AFTERTONE_REMOTE_PORT", raising=False)
    monkeypatch.delenv("AFTERTONE_REMOTE_URL", raising=False)
    monkeypatch.setattr(hook_run, "_ensure_daemon", fail_if_bootstrapped)
    monkeypatch.setattr(sys, "argv", ["hook_run", "--stdin"])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(hook_payload)))

    rc = hook_run.main()
    assert rc == 0
    assert capsys.readouterr().out.strip() == "{}"
    hook_log = (repo / ".cursor" / "hooks" / "state" / "speak_summary-hook.log").read_text(
        encoding="utf-8"
    )
    assert "ssh_no_tunnel_skip" in hook_log


def test_apply_remote_say_policy_enforces_mute_quiet_and_local_playback(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("SPEAK_SUMMARY_IGNORE_QUIET", raising=False)

    # 1. Source machine disabled -> skip
    repo_disabled = _make_fake_repo(tmp_path / "disabled", "enabled = false\n")
    out, reason = _apply_remote_say_policy({"text": "hi"}, str(repo_disabled))
    assert out is None
    assert reason == "disabled"

    # 2. Source machine quiet_hours -> skip
    repo_quiet = _make_fake_repo(
        tmp_path / "quiet",
        'enabled = true\nquiet_hours = "22:00-08:00"\n',
    )
    night = datetime(2026, 6, 1, 23, 30, tzinfo=timezone.utc)
    out, reason = _apply_remote_say_policy({"text": "hi"}, str(repo_quiet), now=night)
    assert out is None
    assert reason == "quiet_hours"

    # 3. Source machine overrides speed/total_step/mode when remote_use_local_playback = true
    repo_local_prefs = _make_fake_repo(
        tmp_path / "prefs",
        """
enabled = true
speed = 1.35
total_step = 8
mode = "interrupt"
lang = "en"
remote_use_local_playback = true
""",
    )
    merged, reason = _apply_remote_say_policy(
        {"text": "Bonjour!!", "lang": "fr", "speed": 1.0, "totalStep": 4, "mode": "queue"},
        str(repo_local_prefs),
    )
    assert reason is None
    assert merged is not None
    assert merged["speed"] == 1.35
    assert merged["totalStep"] == 8
    assert merged["mode"] == "interrupt"
    assert merged["lang"] == "fr"  # remote lang preserved!

    # 4. remote_use_local_playback = false preserves remote speed/totalStep/mode
    repo_remote_prefs = _make_fake_repo(
        tmp_path / "remote_prefs",
        """
enabled = true
speed = 1.35
total_step = 8
mode = "interrupt"
remote_use_local_playback = false
""",
    )
    merged2, reason2 = _apply_remote_say_policy(
        {"text": "Hello!!", "lang": "en", "speed": 1.05, "totalStep": 4, "mode": "queue"},
        str(repo_remote_prefs),
    )
    assert reason2 is None
    assert merged2 is not None
    assert merged2["speed"] == 1.05
    assert merged2["totalStep"] == 4
    assert merged2["mode"] == "queue"


def test_tts_daemon_say_endpoint_respects_remote_header(tmp_path: Path):
    repo = _make_fake_repo(
        tmp_path,
        """
enabled = false
speed = 1.3
total_step = 8
mode = "interrupt"
""",
    )
    worker = _FakeWorker()
    handler = make_handler(worker, 8765, str(repo))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Remote /say is skipped when source machine is globally muted.
        req_remote = urllib.request.Request(
            f"http://127.0.0.1:{port}/say",
            data=json.dumps({"text": "Remote muted test!!"}).encode("utf-8"),
            headers={"Content-Type": "application/json", REMOTE_HEADER: "1"},
            method="POST",
        )
        with urllib.request.urlopen(req_remote, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data == {"skipped": True, "reason": "disabled"}
        assert len(worker.jobs) == 0

        # Plain local /say without X-Aftertone-Remote still enqueues (e.g. `aftertone speak`).
        req_local = urllib.request.Request(
            f"http://127.0.0.1:{port}/say",
            data=json.dumps({"text": "Direct local test!!"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Aftertone-Trace": "trace-abc",
                "X-Aftertone-Hook-T0-Ms": "123456",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_local, timeout=5) as resp:
            assert resp.status == 202
        assert len(worker.jobs) == 1
        assert worker.jobs[0].trace_id == "trace-abc"
        assert worker.jobs[0].hook_t0_ms == 123456
    finally:
        server.shutdown()
        server.server_close()


def test_doctor_and_cli_status_report_ssh_tunnel(tmp_path: Path, monkeypatch, capsys):
    with _RecordingServer() as srv:
        repo = _make_fake_repo(
            tmp_path,
            f"""
enabled = true
summary_mode = "tag_only"
port = 8765
ssh_forward_port = {srv.port}
""",
        )
        monkeypatch.setenv("SSH_CONNECTION", "100.64.0.1 51234 100.64.0.2 22")
        monkeypatch.delenv("AFTERTONE_REMOTE_PORT", raising=False)
        monkeypatch.delenv("AFTERTONE_REMOTE_URL", raising=False)

        rc = cli.cmd_status(type("Args", (), {"repo_root": repo})())
        assert rc == 0
        status = json.loads(capsys.readouterr().out)
        assert status["daemon"] == "remote"
        assert status["ssh_session"] is True
        assert status["remote_mode"] == "remote"
        assert status["remote_target"] == f"http://127.0.0.1:{srv.port}"

        doctor.run_doctor(repo)
        doc_out = json.loads(capsys.readouterr().out)
        assert f"remote_tunnel=up target=http://127.0.0.1:{srv.port}" in doc_out["checks_ok"]
