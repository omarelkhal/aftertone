"""SSH session detection and remote reverse-tunnel resolution for Aftertone."""

from __future__ import annotations

import os
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from aftertone.config import cfg_bool

DEFAULT_SSH_FORWARD_PORT = 18765
REMOTE_HEADER = "X-Aftertone-Remote"

_DISABLED_TOKENS = frozenset({"0", "off", "false", "no", "none"})

RemoteMode = Literal["local", "remote", "ssh_no_tunnel"]


@dataclass(frozen=True)
class RemoteResolution:
    """Resolved transport mode for hook/CLI speech delivery."""

    mode: RemoteMode
    base_url: str | None = None
    port: int | None = None
    ssh_detected: bool = False
    probe_ms: int = 0
    reason: str = ""


def is_ssh_session(env: Mapping[str, str] | None = None) -> bool:
    """Return True when standard OpenSSH environment markers are present."""
    source = os.environ if env is None else env
    return any(
        bool((source.get(key) or "").strip())
        for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    )


def _parse_optional_port(raw: Any, *, default: int | None) -> int | None:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return None if not raw else default
    if isinstance(raw, int):
        if raw == 0:
            return None
        return raw if 1 <= raw <= 65535 else default
    text = str(raw).strip().lower()
    if not text:
        return default
    if text in _DISABLED_TOKENS:
        return None
    if text.isdigit():
        val = int(text)
        if val == 0:
            return None
        if 1 <= val <= 65535:
            return val
    return default


def ssh_forward_port(
    cfg: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> int | None:
    """Resolve the reverse-forwarded localhost port, or None if explicitly disabled."""
    source = os.environ if env is None else env
    env_raw = source.get("AFTERTONE_REMOTE_PORT")
    if env_raw is not None and env_raw.strip() != "":
        return _parse_optional_port(env_raw, default=DEFAULT_SSH_FORWARD_PORT)
    cfg_raw = (cfg or {}).get("ssh_forward_port")
    if cfg_raw is not None:
        return _parse_optional_port(cfg_raw, default=DEFAULT_SSH_FORWARD_PORT)
    return DEFAULT_SSH_FORWARD_PORT


def remote_target_url(
    cfg: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve an explicit remote daemon URL from env or TOML, if configured."""
    source = os.environ if env is None else env
    raw = (source.get("AFTERTONE_REMOTE_URL") or "").strip()
    if not raw and cfg:
        cfg_val = cfg.get("remote_url")
        if isinstance(cfg_val, str):
            raw = cfg_val.strip()
    if not raw or raw.lower() in _DISABLED_TOKENS:
        return None
    return raw.rstrip("/")


def ssh_allow_local_fallback(cfg: Mapping[str, Any] | None = None) -> bool:
    """Whether an SSH session with no reachable tunnel may fall back to a local daemon."""
    if not cfg:
        return False
    return cfg_bool(dict(cfg), "ssh_allow_local_fallback", False)


def probe_healthz_url(base_url: str, timeout: float = 0.35) -> tuple[bool, int]:
    """Probe `<base_url>/healthz` and return `(ok, elapsed_ms)`."""
    t0 = time.perf_counter()
    url = f"{base_url.rstrip('/')}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            ok = resp.status == 200
    except Exception:
        ok = False
    return ok, int((time.perf_counter() - t0) * 1000)


def resolve_remote_endpoint(
    cfg: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    local_port: int | None = None,
    probe: Callable[[str], tuple[bool, int]] | None = None,
) -> RemoteResolution:
    """Decide whether to route speech locally, over a remote SSH tunnel, or skip.

    Priority:
    1. Explicit `AFTERTONE_REMOTE_URL` / `remote_url` -> remote if healthy, else skip.
    2. Reverse-forwarded port (`AFTERTONE_REMOTE_PORT` / `ssh_forward_port`, default 18765):
       - When distinct from `local_port`, always probe (covers tmux sessions started
         locally and later reattached over SSH).
       - When equal to `local_port`, only probe if `is_ssh_session()` is True (so we
         don't misclassify a normal local daemon as remote).
    3. If `is_ssh_session()` is True and no tunnel responded, return `ssh_no_tunnel`
       unless `ssh_allow_local_fallback = true`.
    4. Otherwise return `local`.
    """
    probe_fn = probe or probe_healthz_url
    ssh = is_ssh_session(env)

    explicit_url = remote_target_url(cfg, env)
    if explicit_url:
        ok, ms = probe_fn(explicit_url)
        if ok:
            return RemoteResolution(
                mode="remote",
                base_url=explicit_url,
                ssh_detected=ssh,
                probe_ms=ms,
                reason="remote_url_ok",
            )
        return RemoteResolution(
            mode="ssh_no_tunnel",
            base_url=explicit_url,
            ssh_detected=ssh,
            probe_ms=ms,
            reason="remote_url_unreachable",
        )

    fwd_port = ssh_forward_port(cfg, env)
    should_probe_fwd = fwd_port is not None and (
        local_port is None or fwd_port != local_port or ssh
    )
    if should_probe_fwd and fwd_port is not None:
        base_url = f"http://127.0.0.1:{fwd_port}"
        ok, ms = probe_fn(base_url)
        if ok:
            return RemoteResolution(
                mode="remote",
                base_url=base_url,
                port=fwd_port,
                ssh_detected=ssh,
                probe_ms=ms,
                reason="ssh_tunnel_ok",
            )
        if ssh and not ssh_allow_local_fallback(cfg):
            return RemoteResolution(
                mode="ssh_no_tunnel",
                base_url=base_url,
                port=fwd_port,
                ssh_detected=True,
                probe_ms=ms,
                reason="ssh_tunnel_unreachable",
            )
    elif ssh and not ssh_allow_local_fallback(cfg):
        return RemoteResolution(
            mode="ssh_no_tunnel",
            port=fwd_port,
            ssh_detected=True,
            reason="ssh_forward_disabled",
        )

    return RemoteResolution(
        mode="local",
        port=local_port,
        ssh_detected=ssh,
        reason="local_default",
    )
