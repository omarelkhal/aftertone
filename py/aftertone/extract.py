"""Resolve assistant text from hook JSON and transcript files."""

from __future__ import annotations

import json
import os
from pathlib import Path

from aftertone.sessions import hook_adapter
from aftertone.spoken_tag import parse_spoken_summary


def _content_text(parts: object) -> str:
    if isinstance(parts, str):
        return parts.strip()
    if not isinstance(parts, list):
        return ""
    texts: list[str] = []
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("type") not in ("text", "output_text"):
            continue
        t = p.get("text")
        if isinstance(t, str) and t.strip():
            texts.append(t.strip())
    return "\n".join(texts)


def assistant_text_blocks(lines: list[str]) -> str:
    last_text = ""
    last_spoken_text = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue

        if not isinstance(obj, dict):
            continue

        msg = obj.get("message")
        record = msg if obj.get("type") in ("assistant", "user") and isinstance(msg, dict) else obj
        payload = obj.get("payload")
        if isinstance(payload, dict) and payload.get("type") == "message":
            record = payload

        role = record.get("role")
        if role == "user":
            # Claude records tool results under the user role as well.
            if _content_text(record.get("content")) or isinstance(record.get("message"), str):
                last_text = last_spoken_text = ""
            continue
        if isinstance(payload, dict) and payload.get("type") in ("user_message", "task_started"):
            last_text = last_spoken_text = ""
            continue

        text = ""
        if role == "assistant":
            text = _content_text(record.get("content"))
            if not text and isinstance(msg, (dict, str)):
                text = _content_text(msg.get("content") if isinstance(msg, dict) else msg)
        elif isinstance(payload, dict) and payload.get("type") == "agent_message":
            text = _content_text(payload.get("message"))

        if not text:
            continue
        last_text = text
        if parse_spoken_summary(text)[0]:
            last_spoken_text = text
        elif role == "assistant":
            last_spoken_text = ""

    return last_spoken_text or last_text


def hook_inline_text(hook: dict) -> str:
    # Claude Code Stop / SubagentStop (https://code.claude.com/docs/en/hooks#stop)
    lam = hook.get("last_assistant_message")
    if isinstance(lam, str) and lam.strip():
        return lam.strip()
    for key in ("text", "response", "message", "content"):
        v = hook.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def transcript_assistant_text(hook: dict) -> str:
    if hook_event_name(hook) == "SubagentStop":
        transcript = hook.get("agent_transcript_path")
    else:
        transcript = hook.get("transcript_path") or os.environ.get("CURSOR_TRANSCRIPT_PATH")
    if not transcript or not os.path.isfile(transcript):
        return ""
    with open(transcript, encoding="utf-8", errors="replace") as f:
        return assistant_text_blocks(f.readlines())


def resolve_raw_text(hook: dict, event: str) -> str:
    if event in ("afterAgentResponse", "Stop", "SubagentStop"):
        inline = hook_inline_text(hook)
        if inline:
            if parse_spoken_summary(inline)[0] or (
                event in ("Stop", "SubagentStop") and hook_adapter(hook) == "claude"
            ):
                return inline
            from_transcript = transcript_assistant_text(hook)
            if from_transcript and parse_spoken_summary(from_transcript)[0]:
                return from_transcript
            return inline
        return transcript_assistant_text(hook)
    return transcript_assistant_text(hook)


def hook_event_name(hook: dict) -> str:
    return str(hook.get("hook_event_name") or hook.get("hookEventName") or "")
