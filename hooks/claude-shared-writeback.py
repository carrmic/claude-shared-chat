#!/usr/bin/env python3
"""Pull new Claude turns, then write the finished Cursor turn back."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LOG = Path.home() / ".cursor" / "claude-shared-chats" / "writeback.log"
PULL_LOG = Path.home() / ".cursor" / "claude-shared-chats" / "pull.log"


def helper_path() -> Path:
    candidates = []
    plugin_root = os.environ.get("CURSOR_PLUGIN_ROOT")
    if plugin_root:
        candidates.append(
            Path(plugin_root) / "skills" / "claude-shared-chat" / "scripts" / "claude_shared.py"
        )
    here = Path(__file__).resolve().parent
    candidates.append(here.parent / "skills" / "claude-shared-chat" / "scripts" / "claude_shared.py")
    candidates.append(
        Path.home() / ".cursor" / "skills" / "claude-shared-chat" / "scripts" / "claude_shared.py"
    )
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


HELPER = helper_path()


def log(message: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(message.rstrip() + "\n")


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    status = payload.get("status")
    if status and status != "completed":
        print("{}")
        return 0
    chat_id = payload.get("conversation_id") or payload.get("session_id")
    transcript = payload.get("transcript_path")
    if not chat_id and transcript:
        chat_id = Path(str(transcript)).stem
    if not chat_id:
        print("{}")
        return 0
    start_sync_after_reply(str(chat_id), str(transcript) if transcript else None)
    print("{}")
    return 0


def start_sync_after_reply(chat_id: str, transcript: str | None) -> None:
    hidden = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    binding = subprocess.run(
        [sys.executable, str(HELPER), "binding", "--cursor-chat", chat_id],
        capture_output=True,
        text=True,
        creationflags=hidden,
    )
    try:
        shared = json.loads(binding.stdout or "{}").get("shared")
    except json.JSONDecodeError:
        shared = False
    if not shared:
        log(
            json.dumps(
                {
                    "chatId": chat_id,
                    "shared": False,
                    "transcriptPath": transcript,
                }
            )
        )
        return
    PULL_LOG.parent.mkdir(parents=True, exist_ok=True)
    log_handle = PULL_LOG.open("a", encoding="utf-8")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    command = [
        sys.executable,
        str(HELPER),
        "sync-after-reply",
        "--cursor-chat",
        chat_id,
        "--wait-idle",
        "60",
        "--await-turn",
    ]
    if transcript:
        command.extend(["--cursor-transcript", transcript])
    subprocess.Popen(
        command,
        stdout=log_handle,
        stderr=log_handle,
        creationflags=flags,
        close_fds=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
