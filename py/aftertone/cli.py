#!/usr/bin/env python3
"""Cross-platform Aftertone v2 CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from aftertone.config import cfg_enabled, load_config, summary_mode
from aftertone.defaults import apply_install_defaults
from aftertone.doctor import run_doctor
from aftertone.paths import config_path, install_root, state_dir
from aftertone.remote import REMOTE_HEADER, resolve_remote_endpoint
from aftertone.sessions import (
    cmd_global_off,
    cmd_session_clear,
    cmd_session_list,
    cmd_session_off,
    cmd_session_on,
    cmd_session_toggle,
    load_sessions,
    session_mode,
)


def _repo(explicit: Path | None) -> Path:
    return install_root(explicit)


def _run_py_module(repo: Path, script: str, *args: str) -> int:
    py_dir = repo / "py"
    cmd = [sys.executable, str(py_dir / script), *args]
    return subprocess.call(cmd, cwd=str(py_dir))


def _run_uv(repo: Path, script: str, *args: str) -> int:
    py_dir = repo / "py"
    return subprocess.call(
        ["uv", "run", "python", script, *args],
        cwd=str(py_dir),
    )


def _invoke(repo: Path, script: str, *args: str) -> int:
    if (repo / "py" / ".venv").is_dir():
        return _run_uv(repo, script, *args)
    return _run_py_module(repo, script, *args)


def cmd_on(args: argparse.Namespace) -> int:
    return cmd_session_on(_repo(args.repo_root))


def cmd_off(args: argparse.Namespace) -> int:
    return cmd_session_off(_repo(args.repo_root))


def cmd_toggle(args: argparse.Namespace) -> int:
    return cmd_session_toggle(_repo(args.repo_root))


def cmd_status(args: argparse.Namespace) -> int:
    repo = _repo(args.repo_root)
    cfg = load_config(repo)
    port_file = state_dir(repo) / "tts-daemon.port"
    port = int(cfg.get("port", 8765))
    if port_file.is_file():
        try:
            port = int(port_file.read_text(encoding="utf-8").strip())
        except ValueError:
            pass
    remote = resolve_remote_endpoint(cfg, local_port=port)
    daemon = "down"
    if remote.mode == "remote":
        daemon = "remote"
    else:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as r:
                if r.status == 200:
                    daemon = "up"
        except (urllib.error.URLError, OSError):
            pass
    payload: dict[str, object] = {
        "tts_enabled": cfg_enabled(cfg),
        "session_mode": session_mode(cfg),
        "enabled_sessions": load_sessions(repo),
        "summary_mode": summary_mode(cfg),
        "lang": cfg.get("lang", "en"),
        "voice_type": cfg.get("voice_type", ""),
        "daemon": daemon,
        "port": port,
        "install_root": str(repo),
    }
    if remote.ssh_detected or remote.mode != "local":
        payload["ssh_session"] = remote.ssh_detected
        payload["remote_mode"] = remote.mode
        if remote.base_url:
            payload["remote_target"] = remote.base_url
    print(json.dumps(payload, indent=2))
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    repo = _repo(args.repo_root)
    return _invoke(repo, "tts_daemon_ctl.py", "restart", "--repo-root", str(repo))


def cmd_repair(args: argparse.Namespace) -> int:
    repo = _repo(args.repo_root)
    rc = _invoke(repo, "install_global_hooks.py", "--install-dir", str(repo))
    if rc != 0:
        return rc
    from aftertone.sessions import set_enabled_toml, set_session_mode_toml

    set_enabled_toml(repo, True)
    set_session_mode_toml(repo, "allowlist")
    apply_install_defaults(config_path(repo))
    _invoke(repo, "sync_spoken_rule_lang.py")
    return cmd_restart(args)


def cmd_apply_defaults(args: argparse.Namespace) -> int:
    apply_install_defaults(config_path(_repo(args.repo_root)))
    return 0


def _spoken_log_path(repo: Path) -> Path:
    return state_dir(repo) / "spoken" / f"{date.today().isoformat()}.jsonl"


def _find_spoken_job(repo: Path, job_id: str) -> dict | None:
    log_path = _spoken_log_path(repo)
    if not log_path.is_file():
        return None
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("job_id") == job_id:
            return rec
    return None


def _wait_spoken_job(
    repo: Path, job_id: str, timeout_sec: float
) -> dict | None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        rec = _find_spoken_job(repo, job_id)
        if rec is not None:
            return rec
        time.sleep(0.05)
    return None


def _post_say(
    repo: Path,
    payload: dict[str, object],
    *,
    timeout_sec: float = 60.0,
    base_url: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    if base_url:
        url = f"{base_url.rstrip('/')}/say"
    else:
        cfg = load_config(repo)
        port = int(cfg.get("port", 8765))
        port_file = state_dir(repo) / "tts-daemon.port"
        if port_file.is_file():
            try:
                port = int(port_file.read_text(encoding="utf-8").strip())
            except ValueError:
                pass
        url = f"http://127.0.0.1:{port}/say"
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8")
        body: dict = {}
        if raw.strip():
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {"raw": raw}
        return resp.status, body


def _speak_metrics_out(
    status: int,
    job_id: str,
    client_ms: int,
    metrics: dict,
    *,
    warning: str | None = None,
) -> dict:
    out = {
        "http_status": status,
        "job_id": job_id,
        "first_audio_ms": metrics.get("first_audio_ms"),
        "synth_ms": metrics.get("synth_ms"),
        "play_ms": metrics.get("play_ms"),
        "took_ms": metrics.get("took_ms"),
        "client_total_ms": client_ms,
        "total_step": metrics.get("total_step"),
    }
    if metrics.get("error"):
        out["error"] = metrics["error"]
    if warning:
        out["warning"] = warning
    return out


def cmd_speak(args: argparse.Namespace) -> int:
    repo = _repo(args.repo_root)
    cfg = load_config(repo)
    payload: dict[str, object] = {
        "text": args.text,
        "totalStep": int(cfg.get("total_step", 8)),
        "speed": float(cfg.get("speed", 1.0)),
        "lang": str(cfg.get("lang", "en")),
        "mode": str(cfg.get("mode", "queue")).lower(),
    }
    no_wait = getattr(args, "no_wait", False)
    if not no_wait:
        payload["wait"] = True

    wait_timeout = float(getattr(args, "wait_timeout", 120.0))
    http_timeout = max(60.0, wait_timeout + 15.0) if not no_wait else 60.0
    local_port = int(cfg.get("port", 8765))
    port_file = state_dir(repo) / "tts-daemon.port"
    if port_file.is_file():
        try:
            local_port = int(port_file.read_text(encoding="utf-8").strip())
        except ValueError:
            pass
    remote = resolve_remote_endpoint(cfg, local_port=local_port)
    if remote.mode == "ssh_no_tunnel":
        fwd = remote.port or 18765
        print(
            f"speak failed: SSH session detected with no reachable Aftertone tunnel "
            f"(reason={remote.reason}). Add `RemoteForward {fwd} 127.0.0.1:8765` "
            f"to your local ~/.ssh/config and ensure tts_daemon is running locally.",
            file=sys.stderr,
        )
        return 1

    t0 = time.perf_counter()
    try:
        if remote.mode == "remote" and remote.base_url:
            status, body = _post_say(
                repo,
                payload,
                timeout_sec=http_timeout,
                base_url=remote.base_url,
                extra_headers={REMOTE_HEADER: "1"},
            )
        else:
            status, body = _post_say(repo, payload, timeout_sec=http_timeout)
    except urllib.error.URLError as exc:
        print(f"speak failed: {exc}", file=sys.stderr)
        return 1

    job_id = str(body.get("id") or "")

    if no_wait:
        client_ms = int((time.perf_counter() - t0) * 1000)
        print(json.dumps({"http_status": status, "client_total_ms": client_ms, **body}, indent=2))
        return 0 if status in (200, 202) else 1

    if status == 200 and job_id:
        client_ms = int((time.perf_counter() - t0) * 1000)
        print(
            json.dumps(
                _speak_metrics_out(status, job_id, client_ms, body),
                indent=2,
            )
        )
        return 0 if not body.get("error") else 1

    if not job_id:
        client_ms = int((time.perf_counter() - t0) * 1000)
        print(json.dumps({"http_status": status, "client_total_ms": client_ms, **body}, indent=2))
        return 1 if status >= 400 else 0

    # Old daemon (202 + log without timing fields): poll jsonl fallback.
    rec = _wait_spoken_job(repo, job_id, wait_timeout)
    client_ms = int((time.perf_counter() - t0) * 1000)
    if rec is None:
        print(
            json.dumps(
                {
                    "http_status": status,
                    "job_id": job_id,
                    "error": "timeout_waiting_for_job",
                    "client_total_ms": client_ms,
                    "wait_timeout_sec": wait_timeout,
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    warning = None
    if "first_audio_ms" not in rec:
        warning = (
            f"daemon_outdated: the running daemon at {repo} is missing timing fields. "
            "Update that install's py/ (git pull or copy from dev), then: "
            "uv run --directory py python -m aftertone restart"
        )
    print(
        json.dumps(
            _speak_metrics_out(status, job_id, client_ms, rec, warning=warning),
            indent=2,
        )
    )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    return run_doctor(args.repo_root)


def cmd_prepare(args: argparse.Namespace) -> int:
    from aftertone.config import load_config
    from aftertone.hook_json import decode_hook_bytes, loads_hook_json
    from aftertone.prepare import prepare_payload

    path = Path(args.hook_json)
    hook = loads_hook_json(decode_hook_bytes(path.read_bytes()))
    repo = _repo(args.repo_root)
    out = prepare_payload(hook, load_config(repo), repo)
    if out:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("{}")
    return 0


def _config(repo: Path, *args: str) -> int:
    """Delegate to speak_summary_config.py (TOML edits; optional daemon restart)."""
    return _invoke(repo, "speak_summary_config.py", *args)


def cmd_set_lang(args: argparse.Namespace) -> int:
    return _config(_repo(args.repo_root), "set", "lang", args.code)


def cmd_set_speed(args: argparse.Namespace) -> int:
    return _config(_repo(args.repo_root), "set", "speed", args.value)


def cmd_set_mode(args: argparse.Namespace) -> int:
    return _config(_repo(args.repo_root), "set", "mode", args.mode)


def cmd_set_expression(args: argparse.Namespace) -> int:
    return _config(_repo(args.repo_root), "set", "expression", args.mode)


def cmd_set_voice(args: argparse.Namespace) -> int:
    extra: list[str] = []
    if args.restart:
        extra.append("--restart")
    if args.ensure:
        extra.append("--ensure")
    return _config(_repo(args.repo_root), "set", "voice", args.preset, *extra)


def cmd_session_on_cli(args: argparse.Namespace) -> int:
    return cmd_session_on(_repo(args.repo_root))


def cmd_session_off_cli(args: argparse.Namespace) -> int:
    return cmd_session_off(_repo(args.repo_root), args.session_id)


def cmd_session_list_cli(args: argparse.Namespace) -> int:
    return cmd_session_list(_repo(args.repo_root))


def cmd_session_clear_cli(args: argparse.Namespace) -> int:
    return cmd_session_clear(_repo(args.repo_root))


def cmd_global_off_cli(args: argparse.Namespace) -> int:
    return cmd_global_off(_repo(args.repo_root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aftertone", description="Aftertone v2 CLI")
    parser.add_argument("--repo-root", type=Path, default=None, help="Install root")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, fn, help_text in (
        ("on", cmd_on, "Enable spoken TTS for this chat only"),
        ("off", cmd_off, "Disable spoken TTS for this chat only"),
        ("toggle", cmd_toggle, "Toggle spoken TTS for this chat"),
        ("status", cmd_status, "Show config and daemon status"),
        ("restart", cmd_restart, "Restart TTS daemon"),
        ("repair", cmd_repair, "Re-register hooks and set install defaults"),
        ("apply-defaults", cmd_apply_defaults, "Set tag_only, total_step 8, full spoken_summary tag"),
        ("doctor", cmd_doctor, "Diagnostics"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=fn)

    sp = sub.add_parser(
        "speak",
        help="Speak text via daemon; waits and prints timing (first_audio_ms)",
    )
    sp.add_argument("text", help="Text to synthesize")
    sp.add_argument(
        "--no-wait",
        action="store_true",
        help="Return after queueing (202); do not wait for audio metrics",
    )
    sp.add_argument(
        "--wait-timeout",
        type=float,
        default=120.0,
        metavar="SEC",
        help="Max seconds to wait for job completion (default 120)",
    )
    sp.set_defaults(func=cmd_speak, no_wait=False)

    pp = sub.add_parser("prepare", help="Prepare payload from hook JSON file")
    pp.add_argument("hook_json", help="Path to hook JSON")
    pp.set_defaults(func=cmd_prepare)

    pset = sub.add_parser("set", help="Update speak_summary.toml (no agent-side TOML edits)")
    set_sub = pset.add_subparsers(dest="setting", required=True)

    pl = set_sub.add_parser("lang", help="Set lang and sync spoken-summary rule")
    pl.add_argument("code", help="Language code (e.g. en, fr)")
    pl.set_defaults(func=cmd_set_lang)

    ps = set_sub.add_parser("speed", help="Set playback speed (no daemon restart)")
    ps.add_argument("value", help="Float 0.5–2.0")
    ps.set_defaults(func=cmd_set_speed)

    pm = set_sub.add_parser("mode", help="Set queue or interrupt (no daemon restart)")
    pm.add_argument("mode", choices=("queue", "interrupt"))
    pm.set_defaults(func=cmd_set_mode)

    pe = set_sub.add_parser("expression", help="Set expression_mode (no daemon restart)")
    pe.add_argument("mode", help="off, subtle, expressive, or passthrough")
    pe.set_defaults(func=cmd_set_expression)

    pv = set_sub.add_parser("voice", help="Set voice preset (restarts daemon by default)")
    pv.add_argument("preset", help="Preset id (F4, M1) or display name (Sara)")
    pv.add_argument(
        "--no-restart",
        action="store_true",
        help="Skip daemon restart (not recommended)",
    )
    pv.add_argument(
        "--ensure",
        action="store_true",
        help="Bootstrap voice assets if missing",
    )

    def cmd_set_voice_cli(ns: argparse.Namespace) -> int:
        ns.restart = not ns.no_restart
        return cmd_set_voice(ns)

    pv.set_defaults(func=cmd_set_voice_cli)

    pg = sub.add_parser("global-off", help="Mute spoken TTS in all chats (enabled=false)")
    pg.set_defaults(func=cmd_global_off_cli, session_id=None)

    psess = sub.add_parser(
        "session",
        help="Aliases for on/off/list (same as top-level on/off)",
    )
    sess_sub = psess.add_subparsers(dest="session_cmd", required=True)

    pso = sess_sub.add_parser("on", help="Same as: aftertone on")
    pso.set_defaults(func=cmd_session_on_cli, session_id=None)

    psf = sess_sub.add_parser("off", help="Same as: aftertone off")
    psf.add_argument(
        "--id",
        dest="session_id",
        default=None,
        help="Remove a specific session id without waiting for the next hook",
    )
    psf.set_defaults(func=cmd_session_off_cli)

    psl = sess_sub.add_parser("list", help="Show session_mode and allowlisted ids")
    psl.set_defaults(func=cmd_session_list_cli, session_id=None)

    psc = sess_sub.add_parser("clear", help="Clear all allowlisted session ids")
    psc.set_defaults(func=cmd_session_clear_cli, session_id=None)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
