#!/usr/bin/env python3
"""Claude shared-chat connector for Cursor.

Reads and updates Claude Code session files in place. Cursor uses this so a
shared chat stays on Claude's own transcript, title, tool results, and
Desktop session record.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
CLAUDE_CONFIG_DIR = HOME / ".claude"
PROJECTS_ROOT = CLAUDE_CONFIG_DIR / "projects"
LIVE_ROOT = CLAUDE_CONFIG_DIR / "sessions"
FILE_HISTORY_ROOT = CLAUDE_CONFIG_DIR / "file-history"
DESKTOP_ROOT = Path()
CURSOR_SESSIONS = HOME / ".grok" / "agent-host-daemon" / "sessions"
CURSOR_PROJECTS = HOME / ".grok" / "agent-host-daemon" / "projects"
CURSOR_HOST = HOME / ".grok" / "agent-host-daemon"
BIND_ROOT = HOME / ".cursor" / "claude-shared-chats"
BIND_FILE = BIND_ROOT / "bindings.json"
SETTINGS_FILE = BIND_ROOT / "settings.json"
PENDING_ROOT = BIND_ROOT / "pending"
HANDOFF_FILE = BIND_ROOT / "handoff.json"
BOUND_TITLE_PREFIX = "[C] "
TITLE_SCRIPT = Path(__file__).with_name("set_cursor_title.js")
HIDDEN_PROCESS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def hidden_run(command, **kwargs):
    if sys.platform == "win32":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | HIDDEN_PROCESS
    return subprocess.run(command, **kwargs)
TOOL_MAP = {
    "Read": "Read",
    "Write": "Write",
    "StrReplace": "Edit",
    "EditNotebook": "Edit",
    "Grep": "Grep",
    "Glob": "Glob",
    "Shell": "PowerShell",
    "WebSearch": "WebSearch",
    "WebFetch": "WebFetch",
    "Delete": "Delete",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now(offset_seconds: int = 0) -> str:
    stamp = utc_now().timestamp() + offset_seconds
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_id() -> str:
    return str(uuid.uuid4())


def load_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def append_jsonl(path: Path, rows: list[dict]) -> None:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    payload = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)
    path.write_text(existing + payload, encoding="utf-8")


def pid_alive(pid) -> bool:
    if not pid:
        return False
    pid = int(pid)
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def live_sessions() -> list[dict]:
    found = []
    if not LIVE_ROOT.exists():
        return found
    for path in LIVE_ROOT.glob("*.json"):
        try:
            live = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if live.get("sessionId") and pid_alive(live.get("pid")):
            found.append(live)
    return found


def desktop_sessions_running() -> list[dict]:
    return [row for row in live_sessions() if row.get("entrypoint") == "claude-desktop"]


def desktop_app_running() -> bool:
    if os.name != "nt":
        return bool(desktop_sessions_running())
    import subprocess

    result = hidden_run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "@(Get-Process | Where-Object { $_.Path -like '*\\WindowsApps\\Claude*' }).Count",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return int((result.stdout or "0").strip() or "0") > 0
    except ValueError:
        return bool(desktop_sessions_running())


def can_write() -> bool:
    return not desktop_app_running() and not desktop_sessions_running()


def project_name_for_cwd(cwd: str) -> str:
    return str(cwd).replace(":", "-").replace("\\", "-").replace("/", "-").replace(" ", "-")


def transcript_copies(session_id: str) -> list[Path]:
    copies = []
    if not PROJECTS_ROOT.exists():
        return copies
    for project in PROJECTS_ROOT.iterdir():
        if not project.is_dir():
            continue
        candidate = project / f"{session_id}.jsonl"
        if candidate.is_file():
            copies.append(candidate)
    return copies


def desktop_session_cwd(session_id: str) -> str | None:
    meta_path = find_desktop_meta(session_id)
    if not meta_path:
        return None
    try:
        cwd = json.loads(meta_path.read_text(encoding="utf-8")).get("cwd")
    except Exception:
        return None
    return str(cwd) if cwd else None


def find_transcript(session_id: str) -> Path | None:
    copies = transcript_copies(session_id)
    if not copies:
        return None
    cwd = desktop_session_cwd(session_id)
    if cwd:
        folder = project_name_for_cwd(cwd)
        for copy in copies:
            if copy.parent.name == folder:
                return copy
    return max(copies, key=lambda path: path.stat().st_mtime)


def transcript_row(line: str) -> dict | None:
    try:
        row = json.loads(line)
    except json.JSONDecodeError:
        return None
    return row if isinstance(row, dict) else None


def bring_transcript_current(session_id: str, chosen: Path) -> Path:
    """Copy later turns from another project-folder copy onto the copy Claude has open."""
    chosen_lines = chosen.read_text(encoding="utf-8").splitlines()
    chosen_set = set(chosen_lines)
    known = set()
    for line in chosen_lines:
        row = transcript_row(line)
        if row and row.get("uuid"):
            known.add(str(row["uuid"]))
    additions = []
    for copy in transcript_copies(session_id):
        if copy.resolve() == chosen.resolve():
            continue
        pending = []
        seen_known_tip = False
        for line in copy.read_text(encoding="utf-8").splitlines():
            row = transcript_row(line)
            if not row:
                continue
            uid = str(row["uuid"]) if row.get("uuid") else ""
            if uid and uid in known:
                seen_known_tip = True
                pending = []
                continue
            if (seen_known_tip or not known) and line not in chosen_set:
                pending.append(line)
        if pending and len(pending) > len(additions):
            additions = pending
    if not additions:
        return chosen
    backup_transcript(chosen, session_id)
    with chosen.open("a", encoding="utf-8", newline="\n") as handle:
        for line in additions:
            handle.write(line + "\n")
    return chosen


def find_desktop_meta(session_id: str) -> Path | None:
    if not DESKTOP_ROOT.exists():
        return None
    for path in DESKTOP_ROOT.rglob("local_*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if meta.get("cliSessionId") == session_id:
            return path
    return None


def desktop_visible_session_ids() -> set[str] | None:
    """Session ids Claude Desktop currently lists. None means the Desktop index is unavailable."""
    if not DESKTOP_ROOT.exists():
        return None
    visible = set()
    found_record = False
    for path in DESKTOP_ROOT.rglob("local_*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        found_record = True
        session_id = meta.get("cliSessionId")
        if session_id and meta.get("isArchived") is not True:
            visible.add(str(session_id))
    if not found_record:
        return None
    return visible


def session_title(transcript: Path, session_id: str) -> str:
    title_file = transcript.parent / session_id / "custom-title.json"
    if title_file.exists():
        try:
            title = json.loads(title_file.read_text(encoding="utf-8")).get("customTitle")
            if title:
                return str(title)
        except Exception:
            pass
    meta_path = find_desktop_meta(session_id)
    if meta_path:
        try:
            title = json.loads(meta_path.read_text(encoding="utf-8")).get("title")
            if title:
                return str(title)
        except Exception:
            pass
    return "(untitled)"


def parent_id(node: dict) -> str | None:
    if node.get("parentUuid"):
        return str(node["parentUuid"])
    if node.get("logicalParentUuid"):
        return str(node["logicalParentUuid"])
    return None


def index_nodes(rows: list[dict]) -> tuple[dict, dict, dict | None]:
    nodes = {}
    children = {}
    last_prompt = None
    for row in rows:
        if row.get("type") == "last-prompt":
            last_prompt = row
        uid = row.get("uuid")
        if not uid:
            continue
        nodes[str(uid)] = row
        pid = parent_id(row)
        if pid:
            children.setdefault(pid, []).append(row)
    return nodes, children, last_prompt


def newest_tip(nodes: dict, children: dict, last_prompt: dict | None) -> str | None:
    tip = None
    if last_prompt and last_prompt.get("leafUuid"):
        tip = str(last_prompt["leafUuid"])
    if not tip or tip not in nodes:
        dated = [node for node in nodes.values() if not node.get("isSidechain")]
        dated.sort(key=lambda node: str(node.get("timestamp") or ""))
        if dated:
            tip = str(dated[-1]["uuid"])
    if not tip:
        return None
    seen = set()
    guard = 0
    while tip in children and guard < 20000:
        if tip in seen:
            break
        seen.add(tip)
        nxt = sorted(children[tip], key=lambda node: str(node.get("timestamp") or ""))[-1]
        tip = str(nxt["uuid"])
        guard += 1
    return tip


def walk_chain(nodes: dict, tip: str | None) -> list[dict]:
    chain = []
    seen = set()
    cursor = tip
    guard = 0
    while cursor and cursor in nodes and guard < 20000:
        if cursor in seen:
            break
        seen.add(cursor)
        chain.append(nodes[cursor])
        cursor = parent_id(nodes[cursor])
        guard += 1
    chain.reverse()
    return chain


def current_chain(rows: list[dict]) -> list[dict]:
    nodes, children, last_prompt = index_nodes(rows)
    tip = newest_tip(nodes, children, last_prompt)
    return walk_chain(nodes, tip) if tip else rows


def derived_session_ids(rows: list[dict], session_id: str) -> list[str]:
    found = []
    for row in rows:
        if row.get("type") != "derived-from":
            continue
        for session in row.get("sessions") or []:
            sid = session.get("id")
            if sid and sid != session_id and sid not in found:
                found.append(str(sid))
    return found


def ancestor_session_ids(rows: list[dict], session_id: str) -> list[str]:
    ordered = []
    pending = list(derived_session_ids(rows, session_id))
    seen = {session_id}
    while pending:
        sid = pending.pop(0)
        if sid in seen:
            continue
        seen.add(sid)
        ordered.append(sid)
        path = find_transcript(sid)
        if not path:
            continue
        pending.extend(derived_session_ids(read_jsonl(path), sid))
    return ordered


def derived_ids_from_transcript(path: Path, session_id: str) -> list[str]:
    found = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if "derived-from" not in line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("type") != "derived-from":
                continue
            for session in row.get("sessions") or []:
                sid = session.get("id")
                if sid and sid != session_id and sid not in found:
                    found.append(str(sid))
    return found


def leftover_session_ids(transcripts: list[tuple[str, Path]]) -> set[str]:
    """Session files Claude left behind after continuing the same chat in a newer file."""
    direct = {session_id: derived_ids_from_transcript(path, session_id) for session_id, path in transcripts}
    leftover = set()
    for session_id, _path in transcripts:
        pending = list(direct.get(session_id) or [])
        seen = {session_id}
        while pending:
            ancestor = pending.pop(0)
            if ancestor in seen:
                continue
            seen.add(ancestor)
            leftover.add(ancestor)
            pending.extend(direct.get(ancestor) or [])
    return leftover


def latest_cwd(rows: list[dict], transcript: Path, session_id: str, chain: list[dict] | None = None) -> str | None:
    source = chain if chain is not None else current_chain(rows)
    cwd = None
    recent_paths = []
    for row in source:
        if row.get("cwd"):
            cwd = str(row["cwd"])
        if row.get("type") == "relocated" and row.get("relocatedCwd"):
            cwd = str(row["relocatedCwd"])
        message = row.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                tool_input = block.get("input") or {}
                for key in ("file_path", "path", "target_directory"):
                    value = tool_input.get(key)
                    if isinstance(value, str) and value:
                        recent_paths.append(value)
    suggested = cwd
    meta_path = find_desktop_meta(session_id)
    repos = []
    if meta_path:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            repos = [str(repo) for repo in (meta.get("writtenRepositories") or []) if repo]
        except Exception:
            repos = []
    if cwd and repos and recent_paths:
        cwd_key = str(Path(cwd)).lower()
        best_repo = None
        best_count = 0
        parent_count = 0
        for raw in recent_paths[-40:]:
            raw_key = str(raw).lower()
            if raw_key == cwd_key or raw_key.startswith(cwd_key + "\\") or raw_key.startswith(cwd_key + "/"):
                parent_count += 1
        for repo in repos:
            repo_path = Path(repo)
            if not repo_path.exists():
                continue
            repo_key = str(repo_path).lower()
            if repo_key == cwd_key:
                continue
            if not (repo_key.startswith(cwd_key + "\\") or repo_key.startswith(cwd_key + "/")):
                continue
            count = 0
            for raw in recent_paths[-40:]:
                raw_key = str(raw).lower()
                if raw_key == repo_key or raw_key.startswith(repo_key + "\\") or raw_key.startswith(repo_key + "/"):
                    count += 1
            if count > best_count:
                best_repo = str(repo_path)
                best_count = count
        parent_only = max(parent_count - best_count, 0)
        if best_repo and best_count >= 3 and best_count > parent_only:
            suggested = best_repo
    return suggested


def project_memory_dir(transcript: Path) -> Path:
    return transcript.parent / "memory"


def file_history_dir(session_id: str) -> Path:
    return FILE_HISTORY_ROOT / session_id


def session_context(transcript: Path, session_id: str) -> dict:
    memory_dir = project_memory_dir(transcript)
    history_dir = file_history_dir(session_id)
    memory_files = []
    if memory_dir.exists():
        memory_files = [str(path) for path in sorted(memory_dir.glob("*.md"))]
    history_files = 0
    if history_dir.exists():
        history_files = sum(1 for path in history_dir.iterdir() if path.is_file())
    meta_path = find_desktop_meta(session_id)
    return {
        "memoryDir": str(memory_dir) if memory_dir.exists() else None,
        "memoryFiles": memory_files,
        "fileHistoryDir": str(history_dir) if history_dir.exists() else None,
        "fileHistoryFiles": history_files,
        "desktopMeta": str(meta_path) if meta_path else None,
    }


def user_text_and_images(node: dict) -> tuple[str | None, list[dict]]:
    if node.get("type") != "user" or not node.get("message"):
        return None, []
    content = node["message"].get("content")
    images = []
    if isinstance(content, str):
        return content, images
    parts = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and block.get("text"):
            parts.append(str(block["text"]))
        elif block.get("type") == "image":
            images.append(block)
            parts.append("[image]")
    if parts:
        return "\n".join(parts), images
    return None, images


def is_summary(text: str | None) -> bool:
    return bool(text and text.startswith("This session is being continued from a previous conversation"))


def is_noise(text: str | None) -> bool:
    if not text:
        return True
    return text.startswith(("<local-command-", "<command-name>", "<system-reminder>"))


def save_image_block(block: dict, out_dir: Path, stem: str) -> str | None:
    source = block.get("source") or {}
    data = source.get("data")
    if not data:
        return None
    media = str(source.get("media_type") or "image/png")
    ext = ".png" if "png" in media else ".jpg" if "jpeg" in media or "jpg" in media else ".img"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{stem}{ext}"
    path.write_bytes(base64.b64decode(data))
    return str(path)


def image_block_from_file(path: Path) -> dict:
    media = "image/png"
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        media = "image/jpeg"
    elif suffix == ".webp":
        media = "image/webp"
    elif suffix == ".gif":
        media = "image/gif"
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media,
            "data": base64.b64encode(path.read_bytes()).decode("ascii"),
        },
    }


def load_bindings() -> dict:
    data = load_json(BIND_FILE, {"active": None, "chats": {}})
    data.setdefault("chats", {})
    return data


def resolve_binding(cursor_chat: str | None) -> dict | None:
    if not cursor_chat:
        return None
    return load_bindings()["chats"].get(cursor_chat)


def auto_pull_enabled(binding: dict | None) -> bool:
    return bool(binding) and binding.get("autoPull") is not False


def binding_payload(binding: dict) -> dict:
    payload = dict(binding)
    payload["autoPull"] = auto_pull_enabled(binding)
    return payload


def cursor_chat_exists(chat_id: str | None) -> bool:
    return bool(chat_id) and (CURSOR_SESSIONS / chat_id).exists()


def cursor_chat_title(chat_id: str | None) -> str | None:
    if not chat_id:
        return None
    meta_path = CURSOR_SESSIONS / chat_id / "meta.json"
    meta = load_json(meta_path, None)
    if not isinstance(meta, dict):
        return None
    title = meta.get("title")
    return str(title) if title else None


def marked_bound_title(title: str | None) -> str:
    text = (title or "").strip() or "Claude chat"
    if text.startswith(BOUND_TITLE_PREFIX):
        return text
    return BOUND_TITLE_PREFIX + text


def unmarked_bound_title(title: str | None) -> str:
    text = title or ""
    if text.startswith(BOUND_TITLE_PREFIX):
        return text[len(BOUND_TITLE_PREFIX) :] or "Claude chat"
    return text


def set_cursor_chat_title(chat_id: str, title: str) -> None:
    result = hidden_run(
        ["node", str(TITLE_SCRIPT), "--cursor-chat", chat_id, "--title", title],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Could not rename the Cursor chat.").strip()
        raise SystemExit(detail)


def apply_bound_title(chat_id: str, fallback: str | None = None) -> str:
    current = cursor_chat_title(chat_id) or fallback
    marked = marked_bound_title(current)
    if current != marked:
        set_cursor_chat_title(chat_id, marked)
    return marked


def clear_bound_title(chat_id: str, fallback: str | None = None) -> str | None:
    current = cursor_chat_title(chat_id)
    if current is None:
        return fallback
    plain = unmarked_bound_title(current)
    if current != plain:
        set_cursor_chat_title(chat_id, plain)
    return plain


def drop_stale_bindings(data: dict) -> dict:
    stale = [chat_id for chat_id in list(data.get("chats") or {}) if not cursor_chat_exists(chat_id)]
    for chat_id in stale:
        data["chats"].pop(chat_id, None)
    active = data.get("active") or {}
    if active.get("cursorChatId") and not cursor_chat_exists(active.get("cursorChatId")):
        data["active"] = next(iter(data["chats"].values()), None)
    if stale or (active and data.get("active") != active):
        save_json(BIND_FILE, data)
    return data


def live_session_bindings(session_id: str) -> list[dict]:
    data = drop_stale_bindings(load_bindings())
    return [
        binding
        for binding in data.get("chats", {}).values()
        if binding.get("sessionId") == session_id and cursor_chat_exists(binding.get("cursorChatId"))
    ]


def binding_mismatch(cursor_chat: str | None) -> dict | None:
    # An unbound chat is simply not shared. A workspace move is handled by
    # binding that same continued chat again with its new id.
    return None


def load_settings() -> dict:
    data = load_json(SETTINGS_FILE, {"mayQuitDesktopToWrite": None})
    data.setdefault("mayQuitDesktopToWrite", None)
    return data


def save_settings(data: dict) -> None:
    save_json(SETTINGS_FILE, data)


def unique_paths(paths: list[Path]) -> list[Path]:
    found = []
    seen = set()
    for path in paths:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            continue
        key = str(resolved).lower()
        if key in seen or not resolved.exists():
            continue
        seen.add(key)
        found.append(resolved)
    return found


def usual_claude_config_dirs() -> list[Path]:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    if configured:
        config = Path(configured).expanduser()
        if (config / "projects").is_dir():
            return unique_paths([config])
    return unique_paths([HOME / ".claude"])


def usual_desktop_roots() -> list[Path]:
    found = []
    bases = []
    local = os.environ.get("LOCALAPPDATA")
    roaming = os.environ.get("APPDATA")
    if local:
        bases.extend([Path(local) / "Claude-Data", Path(local) / "Claude"])
    if roaming:
        bases.append(Path(roaming) / "Claude")
    mac = HOME / "Library" / "Application Support" / "Claude"
    bases.append(mac)
    for base in bases:
        if not base.is_dir():
            continue
        direct = base / "claude-code-sessions"
        if direct.is_dir():
            found.append(direct)
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            candidate = child / "claude-code-sessions"
            if candidate.is_dir():
                found.append(candidate)
    return unique_paths(found)


def looks_like_claude_config(path: Path) -> bool:
    if not path.is_dir():
        return False
    projects = path / "projects"
    if not projects.is_dir():
        return False
    return (
        path.name == ".claude"
        or (path / "sessions").is_dir()
        or (path / "settings.json").is_file()
        or (path / "file-history").is_dir()
    )


def broader_claude_matches() -> tuple[list[Path], list[Path]]:
    configs = []
    desktops = []
    roots = [HOME]
    for key in ("LOCALAPPDATA", "APPDATA"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value))
    skip = {"cache", "code cache", "gpucache", "node_modules", ".git", "windows", "temp"}

    def walk(folder: Path, depth: int) -> None:
        if depth < 0 or not folder.is_dir():
            return
        name = folder.name.lower()
        if name in skip:
            return
        if looks_like_claude_config(folder):
            configs.append(folder)
        if folder.name == "claude-code-sessions":
            desktops.append(folder)
        if depth == 0:
            return
        try:
            children = list(folder.iterdir())
        except OSError:
            return
        for child in children:
            if not child.is_dir():
                continue
            child_name = child.name.lower()
            if folder in roots and "claude" not in child_name and child.name != ".claude":
                continue
            walk(child, depth - 1)

    for root in roots:
        walk(root, 3)
    return unique_paths(configs), unique_paths(desktops)


def choose_one(matches: list[Path], label: str) -> Path | None:
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        listed = "\n".join(str(path) for path in matches)
        raise SystemExit(
            f"More than one {label} was found. Ask which folder to use, then save it with paths.\n{listed}"
        )
    return None


def apply_claude_paths(config_dir: Path, desktop_root: Path | None) -> None:
    global CLAUDE_CONFIG_DIR, PROJECTS_ROOT, LIVE_ROOT, FILE_HISTORY_ROOT, DESKTOP_ROOT
    CLAUDE_CONFIG_DIR = config_dir
    PROJECTS_ROOT = config_dir / "projects"
    LIVE_ROOT = config_dir / "sessions"
    FILE_HISTORY_ROOT = config_dir / "file-history"
    DESKTOP_ROOT = desktop_root if desktop_root else Path()


def saved_claude_paths() -> dict | None:
    saved = load_settings().get("claudePaths")
    if not isinstance(saved, dict):
        return None
    config = saved.get("configDir")
    projects = saved.get("projectsRoot")
    if not config or not projects:
        return None
    if not Path(projects).is_dir():
        return None
    return saved


def discover_claude_paths() -> dict:
    configs = usual_claude_config_dirs()
    config = choose_one(configs, "Claude config folder")
    if config is None or not (config / "projects").is_dir():
        broader_configs, broader_desktops = broader_claude_matches()
        if config is None or not (config / "projects").is_dir():
            config = choose_one(broader_configs, "Claude config folder")
    else:
        broader_desktops = []
    if config is None or not (config / "projects").is_dir():
        raise SystemExit(
            "Claude chat folders were not found. Ask where the Claude chats are stored, then save that folder with paths --config."
        )
    desktops = usual_desktop_roots()
    desktop = choose_one(desktops, "Claude Desktop chat-list folder")
    if desktop is None:
        if not broader_desktops:
            _configs, broader_desktops = broader_claude_matches()
        desktop = choose_one(broader_desktops, "Claude Desktop chat-list folder")
    return {
        "configDir": str(config),
        "projectsRoot": str(config / "projects"),
        "sessionsRoot": str(config / "sessions"),
        "fileHistoryRoot": str(config / "file-history"),
        "desktopRoot": str(desktop) if desktop else None,
    }


def remember_claude_paths(paths: dict) -> None:
    settings = load_settings()
    settings["claudePaths"] = paths
    save_settings(settings)


def resolve_claude_paths() -> dict:
    saved = saved_claude_paths()
    if saved:
        desktop = Path(saved["desktopRoot"]) if saved.get("desktopRoot") else None
        if desktop and not desktop.is_dir():
            found = usual_desktop_roots() or broader_claude_matches()[1]
            desktop = choose_one(found, "Claude Desktop chat-list folder")
            saved["desktopRoot"] = str(desktop) if desktop else None
            remember_claude_paths(saved)
        apply_claude_paths(Path(saved["configDir"]), desktop)
        return saved
    paths = discover_claude_paths()
    remember_claude_paths(paths)
    apply_claude_paths(Path(paths["configDir"]), Path(paths["desktopRoot"]) if paths.get("desktopRoot") else None)
    return paths


def looks_like_cursor_host(path: Path) -> bool:
    if not path.is_dir():
        return False
    return (path / "sessions").is_dir() or (path / "projects").is_dir()


def cursor_host_from_folder(path: Path) -> Path | None:
    try:
        folder = path.expanduser()
    except OSError:
        return None
    candidates = [
        folder,
        folder / "agent-host-daemon",
        folder / ".grok" / "agent-host-daemon",
    ]
    if folder.name in {"sessions", "projects"}:
        candidates.append(folder.parent)
    for candidate in candidates:
        if looks_like_cursor_host(candidate):
            return candidate
    return None


def cursor_host_from_transcripts(path: Path) -> Path | None:
    try:
        folder = path.expanduser()
    except OSError:
        return None
    if folder.name == "agent-transcripts" and folder.parent.parent.name == "projects":
        host = folder.parent.parent.parent
        if looks_like_cursor_host(host):
            return host
    return None


def cursor_paths_from_host(host: Path) -> dict:
    resolved = host.resolve()
    return {
        "hostRoot": str(resolved),
        "sessionsRoot": str((resolved / "sessions").resolve()),
        "projectsRoot": str((resolved / "projects").resolve()),
    }


def usual_cursor_hosts() -> list[Path]:
    grok_home = os.environ.get("GROK_HOME")
    if grok_home:
        host = cursor_host_from_folder(Path(grok_home))
        if host:
            return unique_paths([host])
    found = []
    transcripts = os.environ.get("AGENT_TRANSCRIPTS")
    if transcripts:
        host = cursor_host_from_transcripts(Path(transcripts))
        if host:
            found.append(host)
    found.append(HOME / ".grok" / "agent-host-daemon")
    return [path for path in unique_paths(found) if looks_like_cursor_host(path)]


def broader_cursor_matches() -> list[Path]:
    found = []
    roots = [HOME]
    grok_home = os.environ.get("GROK_HOME")
    if grok_home:
        roots.append(Path(grok_home).expanduser())
    skip = {"cache", "code cache", "gpucache", "node_modules", ".git", "windows", "temp"}

    def walk(folder: Path, depth: int) -> None:
        if depth < 0 or not folder.is_dir():
            return
        name = folder.name.lower()
        if name in skip:
            return
        if folder.name == "agent-host-daemon" and looks_like_cursor_host(folder):
            found.append(folder)
        if depth == 0:
            return
        try:
            children = list(folder.iterdir())
        except OSError:
            return
        for child in children:
            if not child.is_dir():
                continue
            child_name = child.name.lower()
            if folder in roots and child_name not in {".grok", "grok"} and "grok" not in child_name:
                continue
            walk(child, depth - 1)

    for root in roots:
        walk(root, 4)
    return unique_paths(found)


def apply_cursor_paths(paths: dict) -> None:
    global CURSOR_HOST, CURSOR_SESSIONS, CURSOR_PROJECTS
    CURSOR_HOST = Path(paths["hostRoot"])
    CURSOR_SESSIONS = Path(paths["sessionsRoot"])
    CURSOR_PROJECTS = Path(paths["projectsRoot"])


def saved_cursor_paths() -> dict | None:
    saved = load_settings().get("cursorPaths")
    if not isinstance(saved, dict):
        return None
    sessions = saved.get("sessionsRoot")
    projects = saved.get("projectsRoot")
    host = saved.get("hostRoot")
    if not sessions or not projects or not host:
        return None
    if not Path(sessions).is_dir():
        return None
    return saved


def discover_cursor_paths() -> dict:
    host = choose_one(usual_cursor_hosts(), "Cursor chat folder")
    if host is None:
        host = choose_one(broader_cursor_matches(), "Cursor chat folder")
    if host is None:
        raise SystemExit(
            "Cursor chat folders were not found. Ask where the Cursor chats are stored, then save that folder with paths --cursor."
        )
    return cursor_paths_from_host(host)


def remember_cursor_paths(paths: dict) -> None:
    settings = load_settings()
    settings["cursorPaths"] = paths
    save_settings(settings)


def resolve_cursor_paths() -> dict:
    saved = saved_cursor_paths()
    if saved:
        apply_cursor_paths(saved)
        return saved
    paths = discover_cursor_paths()
    remember_cursor_paths(paths)
    apply_cursor_paths(paths)
    return paths


def current_paths() -> dict:
    return {
        "claudePaths": resolve_claude_paths(),
        "cursorPaths": resolve_cursor_paths(),
    }


def cmd_paths(args) -> int:
    if args.config or args.desktop or args.cursor:
        settings = load_settings()
        if args.config or args.desktop:
            current = settings.get("claudePaths") if isinstance(settings.get("claudePaths"), dict) else {}
            config = Path(args.config).expanduser() if args.config else Path(current.get("configDir") or "")
            if args.config and (config / "projects").is_dir():
                config_dir = config
            elif args.config and config.name == "projects" and config.is_dir():
                config_dir = config.parent
            elif args.config:
                raise SystemExit("Pass the Claude config folder, or its projects folder.")
            else:
                config_dir = Path(current.get("configDir") or "")
            if not config_dir or not (config_dir / "projects").is_dir():
                raise SystemExit("That folder does not contain Claude projects.")
            desktop = Path(args.desktop).expanduser() if args.desktop else (Path(current["desktopRoot"]) if current.get("desktopRoot") else None)
            if args.desktop and not desktop.is_dir():
                raise SystemExit("That Claude Desktop chat-list folder was not found.")
            paths = {
                "configDir": str(config_dir.resolve()),
                "projectsRoot": str((config_dir / "projects").resolve()),
                "sessionsRoot": str((config_dir / "sessions").resolve()),
                "fileHistoryRoot": str((config_dir / "file-history").resolve()),
                "desktopRoot": str(desktop.resolve()) if desktop else None,
            }
            remember_claude_paths(paths)
            apply_claude_paths(config_dir, desktop)
        if args.cursor:
            host = cursor_host_from_folder(Path(args.cursor))
            if host is None:
                raise SystemExit("Pass the Cursor chat folder, its sessions folder, or its projects folder.")
            cursor_paths = cursor_paths_from_host(host)
            remember_cursor_paths(cursor_paths)
            apply_cursor_paths(cursor_paths)
        print(json.dumps(current_paths(), indent=2))
        return 0
    print(json.dumps(current_paths(), indent=2))
    return 0


def is_copy_transcript(transcript: Path) -> bool:
    text = str(transcript)
    temp_root = str(Path(os.environ.get("TEMP", "")).resolve()).lower()
    return (
        "cursor-handoff-backups" in text
        or "claude-shared-test" in text
        or text.lower().startswith(temp_root)
    )


def pending_file(session_id: str, transcript: Path) -> Path:
    if is_copy_transcript(transcript):
        return PENDING_ROOT / f"copy-{session_id}.json"
    return PENDING_ROOT / f"{session_id}.json"


def load_pending(session_id: str, transcript: Path) -> dict:
    data = load_json(
        pending_file(session_id, transcript),
        {
            "sessionId": session_id,
            "transcript": str(transcript),
            "expectedLeafUuid": None,
            "turns": [],
        },
    )
    data.setdefault("turns", [])
    return data


def save_pending(session_id: str, transcript: Path, data: dict) -> None:
    path = pending_file(session_id, transcript)
    waiting = [turn for turn in data.get("turns") or [] if not turn.get("written")]
    if not waiting:
        if path.exists():
            path.unlink()
        stash = PENDING_ROOT / path.stem
        if stash.exists():
            shutil.rmtree(stash, ignore_errors=True)
        return
    data["turns"] = waiting
    save_json(path, data)


def current_leaf(transcript: Path) -> str | None:
    rows = read_jsonl(transcript)
    nodes, children, last_prompt = index_nodes(rows)
    return newest_tip(nodes, children, last_prompt)


def skips_claude_write(turn: dict | None) -> bool:
    if not turn:
        return False
    if turn.get("writeBack") is False:
        return True
    return turn.get("skipClaudeWrite") is True


HELPER_SCRIPT_MARKERS = (
    "claude_shared.py",
    "append_claude_turns.js",
    "create_filled_chat.js",
    "set_cursor_title.js",
)


def tool_command_text(tool: dict) -> str:
    tool_input = tool.get("input") or {}
    return str(tool_input.get("command") or tool_input.get("cmd") or "")


def helper_wrapper_statement(statement: str) -> bool:
    text = statement.strip()
    if not text or text.startswith("#"):
        return True
    lowered = text.lower()
    return lowered.startswith(("write-host", "write-output", "echo ", "echo\t"))


def helper_statement(statement: str) -> bool:
    lowered = statement.lower().replace("/", "\\")
    return any(marker in lowered for marker in HELPER_SCRIPT_MARKERS)


def is_shared_chat_helper_tool(tool: dict) -> bool:
    command = tool_command_text(tool)
    if not command.strip():
        return False
    statements = [part.strip() for part in re.split(r"[;\n]|&&|\|\|", command) if part.strip()]
    saw_helper = False
    for statement in statements:
        if helper_wrapper_statement(statement):
            continue
        if helper_statement(statement):
            saw_helper = True
            continue
        return False
    return saw_helper


def tools_for_claude(turn: dict) -> list[dict]:
    return [tool for tool in turn.get("tools") or [] if not is_shared_chat_helper_tool(tool)]


def claude_assistant_text(text: str) -> str:
    assistant = str(text or "")
    prefix = "injected from Cursor"
    if assistant.startswith(prefix):
        assistant = assistant[len(prefix) :].lstrip("\n")
    return assistant


def find_cursor_transcript(chat_id: str | None, hinted: str | None = None) -> Path | None:
    if hinted:
        path = Path(hinted)
        if path.exists():
            return path
    if not chat_id or not CURSOR_PROJECTS.exists():
        return None
    matches = sorted(CURSOR_PROJECTS.glob(f"*/agent-transcripts/{chat_id}/{chat_id}.jsonl"))
    if not matches:
        matches = sorted(CURSOR_PROJECTS.glob(f"**/agent-transcripts/{chat_id}/{chat_id}.jsonl"))
    return matches[0] if matches else None


def turn_has_user(turn: dict | None) -> bool:
    return bool(turn) and bool(str(turn.get("user") or "").strip())


def turn_has_reply(turn: dict | None) -> bool:
    return bool(turn) and bool(str(turn.get("assistant") or "").strip())


def finished_live_turns(path: Path) -> list[dict]:
    try:
        turns = cursor_turns_from_transcript(path)
    except (OSError, json.JSONDecodeError):
        return []
    return [turn for turn in turns if turn.get("live") and turn_has_user(turn)]


def transcript_has_finished_live_turn(path: Path) -> bool:
    return bool(finished_live_turns(path))


def transcript_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def turn_written_to_claude(transcript: Path, turn: dict) -> bool:
    return claude_chain_has_turn(transcript, turn) or transcript_has_turn(transcript, turn)


def wait_for_cursor_transcript(
    chat_id: str | None,
    hinted: str | None = None,
    timeout: float = 30,
    claude_transcript: Path | None = None,
    await_new_turn: bool = False,
) -> Path | None:
    deadline = time.time() + timeout
    path = None
    stable_signature = None
    stable_since = None
    written_wait_deadline = None
    reply_wait_deadline = None
    while True:
        path = find_cursor_transcript(chat_id, hinted)
        live_turns = finished_live_turns(path) if path else []
        signature = transcript_signature(path) if path else None
        if path and live_turns and signature:
            if signature != stable_signature:
                stable_signature = signature
                stable_since = time.time()
                written_wait_deadline = None
                reply_wait_deadline = None
            settled = stable_since is not None and time.time() - stable_since >= 1
            if settled:
                latest = live_turns[-1]
                if not turn_has_reply(latest):
                    if reply_wait_deadline is None:
                        reply_wait_deadline = time.time() + 8
                    if time.time() < reply_wait_deadline and time.time() < deadline:
                        time.sleep(0.25)
                        continue
                latest_written = bool(
                    claude_transcript
                    and claude_transcript.exists()
                    and turn_written_to_claude(claude_transcript, latest)
                )
                if not await_new_turn or not latest_written:
                    return path
                if written_wait_deadline is None:
                    written_wait_deadline = time.time() + 8
                elif time.time() >= written_wait_deadline:
                    return path
        if time.time() >= deadline:
            return path
        time.sleep(0.25)


def cursor_message_text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            parts.append(str(block["text"]))
    return "\n".join(parts)


def clean_cursor_user_text(text: str) -> str:
    raw = str(text or "")
    start = raw.find("<user_query>")
    end = raw.find("</user_query>")
    if start >= 0 and end > start:
        return raw[start + len("<user_query>") : end].strip()
    return raw.strip()


def is_live_cursor_user_text(text: str) -> bool:
    raw = str(text or "")
    return "<user_query>" in raw and "</user_query>" in raw


def cursor_turns_from_transcript(path: Path) -> list[dict]:
    turns = []
    current = None

    def finish() -> None:
        nonlocal current
        if current and turn_has_user(current):
            turns.append(current)
        current = None

    for row in read_jsonl(path):
        role = row.get("role")
        content = (row.get("message") or {}).get("content")
        if role == "user":
            finish()
            raw = cursor_message_text(content)
            current = {
                "user": clean_cursor_user_text(raw),
                "rawUser": raw,
                "live": is_live_cursor_user_text(raw),
                "userImages": [],
                "assistant": "",
                "tools": [],
                "hasAssistantRow": False,
                "writeBack": True,
            }
            continue
        if role != "assistant" or current is None:
            continue
        current["hasAssistantRow"] = True
        texts = []
        for block in content or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text"):
                texts.append(str(block["text"]))
            elif block.get("type") == "tool_use":
                tool_input = block.get("input") or {}
                tool = {
                    "name": block.get("name") or "Read",
                    "input": tool_input,
                    "result": "Tool completed.",
                    "resultImages": [],
                }
                path_value = tool_input.get("path") or tool_input.get("file_path") or tool_input.get("target_directory")
                if path_value and Path(str(path_value)).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                    tool["resultImages"] = [str(path_value)]
                    tool["result"] = f"Read {path_value}"
                current["tools"].append(tool)
        if texts:
            current["assistant"] = "\n\n".join(
                part for part in [current.get("assistant"), *texts] if str(part or "").strip()
            )
    finish()
    return turns


def claude_chain_has_turn(transcript: Path, turn: dict) -> bool:
    rows = read_jsonl(transcript)
    chain = current_chain(rows)
    wanted_user = str(turn.get("user") or "")
    wanted_assistant = claude_assistant_text(turn.get("assistant") or "")
    labeled = "injected from Cursor\n\n" + wanted_assistant if wanted_assistant else wanted_assistant
    pending_user = None
    for node in chain:
        text, _images = user_text_and_images(node)
        if node.get("type") == "user" and (node.get("origin") or {}).get("kind") == "human" and text and not is_noise(text):
            pending_user = text
            continue
        if node.get("type") != "assistant" or not pending_user:
            continue
        content = (node.get("message") or {}).get("content") or []
        texts = [
            str(block.get("text"))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text") or "").strip()
        ]
        stop_reason = (node.get("message") or {}).get("stop_reason")
        if not texts:
            if wanted_assistant == "" and stop_reason == "end_turn" and pending_user == wanted_user:
                return True
            continue
        assistant = "\n".join(texts)
        if pending_user == wanted_user and assistant in {wanted_assistant, labeled}:
            return True
        pending_user = None
    return False


def transcript_has_turn(transcript: Path, turn: dict) -> bool:
    rows = read_jsonl(transcript)
    chain = current_chain(rows)
    last_user = None
    last_assistant = None
    for node in chain:
        text, _images = user_text_and_images(node)
        if node.get("type") == "user" and (node.get("origin") or {}).get("kind") == "human" and text and not is_noise(text):
            last_user = text
            last_assistant = None
        if node.get("type") == "assistant":
            content = (node.get("message") or {}).get("content") or []
            texts = [
                str(block.get("text"))
                for block in content
                if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text") or "").strip()
            ]
            if texts:
                last_assistant = "\n".join(texts)
            elif (node.get("message") or {}).get("stop_reason") == "end_turn":
                last_assistant = ""
    assistant = claude_assistant_text(turn.get("assistant") or "")
    labeled = "injected from Cursor\n\n" + assistant if assistant else assistant
    user_text = str(turn.get("user") or "")
    user_images = turn.get("userImages") or []
    expected_user = user_text if not user_images else "[image]\n" + user_text
    if assistant:
        return last_assistant in {assistant, labeled} and last_user in {user_text, expected_user}
    return last_assistant == "" and last_user in {user_text, expected_user}


def stash_turn_files(turn: dict, session_id: str, transcript: Path, turn_id: str) -> dict:
    stashed = json.loads(json.dumps(turn))
    stash_dir = PENDING_ROOT / pending_file(session_id, transcript).stem / turn_id
    copied_user = []
    for index, image_path in enumerate(turn.get("userImages") or [], start=1):
        source = Path(image_path)
        if source.exists():
            stash_dir.mkdir(parents=True, exist_ok=True)
            dest = stash_dir / f"user-{index}{source.suffix or '.png'}"
            shutil.copy2(source, dest)
            copied_user.append(str(dest))
    stashed["userImages"] = copied_user
    tools = []
    for tool_index, tool in enumerate(turn.get("tools") or [], start=1):
        copied_tool = dict(tool)
        copied_images = []
        for image_index, image_path in enumerate(tool.get("resultImages") or [], start=1):
            source = Path(image_path)
            if source.exists():
                stash_dir.mkdir(parents=True, exist_ok=True)
                dest = stash_dir / f"tool-{tool_index}-{image_index}{source.suffix or '.png'}"
                shutil.copy2(source, dest)
                copied_images.append(str(dest))
        copied_tool["resultImages"] = copied_images
        tools.append(copied_tool)
    stashed["tools"] = tools
    return stashed


def queue_turn(session_id: str, transcript: Path, turn: dict, cwd: str | None, cursor_chat: str | None) -> dict:
    pending = load_pending(session_id, transcript)
    wanted_user = str(turn.get("user") or "")
    for item in pending.get("turns") or []:
        if item.get("written"):
            continue
        if str((item.get("turn") or {}).get("user") or "") == wanted_user:
            return {
                "queued": True,
                "turnId": item.get("id"),
                "pendingTurns": len([row for row in pending.get("turns") or [] if not row.get("written")]),
                "pendingFile": str(pending_file(session_id, transcript)),
                "expectedLeafUuid": pending.get("expectedLeafUuid"),
                "alreadyQueued": True,
                "advice": "Claude Desktop is still open. The turn is queued and will write back automatically after Desktop is fully quit.",
            }
    if not pending.get("expectedLeafUuid"):
        pending["expectedLeafUuid"] = current_leaf(transcript)
    turn_id = new_id()
    pending["sessionId"] = session_id
    pending["transcript"] = str(transcript)
    pending["turns"].append(
        {
            "id": turn_id,
            "queuedAt": iso_now(),
            "cursorChatId": cursor_chat,
            "cwd": cwd,
            "written": False,
            "turn": stash_turn_files(turn, session_id, transcript, turn_id),
        }
    )
    save_pending(session_id, transcript, pending)
    return {
        "queued": True,
        "turnId": turn_id,
        "pendingTurns": len(pending["turns"]),
        "pendingFile": str(pending_file(session_id, transcript)),
        "expectedLeafUuid": pending.get("expectedLeafUuid"),
        "advice": "Claude Desktop is still open. The turn is queued and will write back automatically after Desktop is fully quit.",
    }


def reconcile_pending(session_id: str, transcript: Path) -> tuple[dict, int]:
    pending = load_pending(session_id, transcript)
    waiting = [turn for turn in pending.get("turns") or [] if not turn.get("written")]
    skipped = 0
    while waiting and transcript_has_turn(transcript, waiting[0].get("turn") or {}):
        waiting[0]["written"] = True
        waiting = waiting[1:]
        pending["expectedLeafUuid"] = current_leaf(transcript)
        skipped += 1
    pending["turns"] = waiting
    if skipped:
        save_pending(session_id, transcript, pending)
    return pending, skipped


def pending_conflict(session_id: str, transcript: Path) -> dict | None:
    pending, _skipped = reconcile_pending(session_id, transcript)
    waiting = [turn for turn in pending.get("turns") or [] if not turn.get("written")]
    if not waiting:
        return None
    expected = pending.get("expectedLeafUuid")
    current = current_leaf(transcript)
    if expected and current and expected != current:
        return {
            "conflict": True,
            "sessionId": session_id,
            "expectedLeafUuid": expected,
            "currentLeafUuid": current,
            "pendingTurns": len(waiting),
            "advice": "Claude's transcript moved on while turns were waiting. Ask before writing the queued turns.",
        }
    return None


def wait_for_write(timeout: float = 12) -> bool:
    deadline = time.time() + timeout
    while True:
        if can_write():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.4)


def stop_pid(pid) -> None:
    if not pid:
        return
    hidden_run(
        ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
        capture_output=True,
        check=False,
    )


def quit_desktop_app() -> dict:
    hidden_run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            (
                "$procs = Get-Process | Where-Object { $_.Path -like '*\\WindowsApps\\Claude*' }; "
                "foreach ($p in $procs) { try { $p.CloseMainWindow() | Out-Null } catch {} }"
            ),
        ],
        check=False,
    )
    if not wait_for_write(6):
        hidden_run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                (
                    "$left = Get-Process | Where-Object { $_.Path -like '*\\WindowsApps\\Claude*' }; "
                    "if ($left) { $left | Stop-Process -Force }"
                ),
            ],
            check=False,
        )
        for row in desktop_sessions_running():
            stop_pid(row.get("pid"))
        wait_for_write(8)
    return {
        "claudeDesktopAppRunning": desktop_app_running(),
        "claudeDesktopSessionRunning": bool(desktop_sessions_running()),
        "canWrite": can_write(),
    }


def ensure_writable(allow_copy: bool, transcript: Path) -> bool:
    if allow_copy and is_copy_transcript(transcript):
        return True
    if can_write():
        return True
    if load_settings().get("mayQuitDesktopToWrite") is True:
        for _attempt in range(3):
            quit_desktop_app()
            if can_write():
                return True
        return can_write()
    return False


def cmd_list(_args) -> int:
    live = {row.get("sessionId"): row for row in live_sessions()}
    transcripts = []
    if PROJECTS_ROOT.exists():
        for project in PROJECTS_ROOT.iterdir():
            if not project.is_dir():
                continue
            for transcript in project.glob("*.jsonl"):
                transcripts.append((transcript.stem, transcript))
    leftover = leftover_session_ids(transcripts)
    visible = desktop_visible_session_ids()
    rows = []
    hidden = 0
    unlisted = 0
    for session_id, transcript in transcripts:
        if session_id in leftover:
            hidden += 1
            continue
        if visible is not None and session_id not in visible:
            unlisted += 1
            continue
        rows.append(
            {
                "title": session_title(transcript, session_id),
                "sessionId": session_id,
                "project": transcript.parent.name,
                "sizeMB": round(transcript.stat().st_size / (1024 * 1024), 1),
                "lastWrite": datetime.fromtimestamp(transcript.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "live": session_id in live,
                "transcript": str(transcript),
            }
        )
    newest = {}
    for row in rows:
        current = newest.get(row["sessionId"])
        if current is None or row["lastWrite"] > current["lastWrite"]:
            newest[row["sessionId"]] = row
    rows = list(newest.values())
    rows.sort(key=lambda row: row["lastWrite"], reverse=True)
    if hidden:
        print(f"Hidden {hidden} earlier copies of chats that Claude continued in a newer file.")
    if unlisted:
        print(f"Hidden {unlisted} chats that Claude Desktop no longer lists.")
    for row in rows:
        state = "LIVE" if row["live"] else "closed"
        print(
            f"{row['lastWrite']} | {row['title']} | {row['sizeMB']} MB | {state} | {row['project']} | {row['sessionId']}"
        )
    return 0


def cmd_status(args) -> int:
    live = live_sessions()
    desktop = [row for row in live if row.get("entrypoint") == "claude-desktop"]
    target = [row for row in live if args.session and row.get("sessionId") == args.session]
    app_running = desktop_app_running()
    payload = {
        "claudeDesktopAppRunning": app_running,
        "claudeDesktopSessionRunning": bool(desktop),
        "targetSessionRunning": bool(target) if args.session else None,
        "liveSessions": [
            {
                "pid": row.get("pid"),
                "sessionId": row.get("sessionId"),
                "name": row.get("name"),
                "entrypoint": row.get("entrypoint"),
                "status": row.get("status"),
                "cwd": row.get("cwd"),
            }
            for row in live
        ],
        "canWrite": can_write(),
        "mayQuitDesktopToWrite": load_settings().get("mayQuitDesktopToWrite"),
        "pendingTurns": 0,
        "advice": (
            "Claude Desktop is still open. Fully quit Claude Desktop before writing."
            if not can_write()
            else "Claude Desktop is fully quit. Writing is allowed."
        ),
    }
    if args.session:
        transcript = find_transcript(args.session)
        if transcript:
            pending = load_pending(args.session, transcript)
            payload["pendingTurns"] = len([turn for turn in pending.get("turns") or [] if not turn.get("written")])
            conflict = pending_conflict(args.session, transcript)
            if conflict:
                payload["pendingConflict"] = conflict
    print(json.dumps(payload, indent=2))
    return 0


def cmd_bind(args) -> int:
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat for the Cursor chat to bind.")
    transcript = Path(args.transcript) if args.transcript else find_transcript(args.session)
    if not transcript or not transcript.exists():
        raise SystemExit(f"Transcript not found for session {args.session}")
    session_id = args.session or transcript.stem
    rows = read_jsonl(transcript)
    cwd = args.cwd or latest_cwd(rows, transcript, session_id)
    binding = {
        "sessionId": session_id,
        "transcript": str(transcript),
        "title": session_title(transcript, session_id),
        "cwd": cwd,
        "cursorChatId": args.cursor_chat,
        "boundAt": iso_now(),
        "shared": True,
        "autoPull": True,
    }
    cursor_transcript = find_cursor_transcript(args.cursor_chat)
    if cursor_transcript:
        binding["cursorTranscript"] = str(cursor_transcript)
        binding["cursorTurnsAtBind"] = len(cursor_turns_from_transcript(cursor_transcript))
    binding.update(claude_pull_marker(transcript))
    live = [
        item
        for item in live_session_bindings(session_id)
        if item.get("cursorChatId") != args.cursor_chat
    ]
    if live and not args.replace:
        print(
            json.dumps(
                {
                    "alreadyBound": True,
                    "sessionId": session_id,
                    "existing": live,
                },
                indent=2,
            )
        )
        return 1
    data = drop_stale_bindings(load_bindings())
    replaced = []
    if args.replace:
        for chat_id, item in list(data["chats"].items()):
            if item.get("sessionId") == session_id and chat_id != args.cursor_chat:
                if "autoPull" in item:
                    binding["autoPull"] = item.get("autoPull") is not False
                data["chats"].pop(chat_id, None)
                replaced.append(chat_id)
    if args.cursor_chat:
        data["chats"][args.cursor_chat] = binding
    data["active"] = binding
    save_json(BIND_FILE, data)
    for chat_id in replaced:
        if cursor_chat_exists(chat_id):
            clear_bound_title(chat_id, binding.get("title"))
    binding["cursorTitle"] = apply_bound_title(args.cursor_chat, binding.get("title"))
    print(json.dumps(binding, indent=2))
    return 0


def cmd_bound(args) -> int:
    if not args.session:
        raise SystemExit("Pass --session for the Claude session to check.")
    live = live_session_bindings(args.session)
    print(json.dumps({"sessionId": args.session, "bound": bool(live), "chats": live}, indent=2))
    return 0


def cmd_binding(args) -> int:
    if not args.cursor_chat:
        print(json.dumps({"shared": False, "needsChatId": True}, indent=2))
        return 0
    binding = resolve_binding(args.cursor_chat)
    print(json.dumps(binding_payload(binding) if binding else {"shared": False}, indent=2))
    return 0


def clip_turn(text: str, limit: int = 700) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def spoken_turns_from_chain(rows: list[dict]) -> list[dict]:
    spoken = []
    for node in current_chain(rows):
        if node.get("isSidechain"):
            continue
        text, _images = user_text_and_images(node)
        if node.get("type") == "user" and (node.get("origin") or {}).get("kind") == "human" and text and not is_noise(text) and not is_summary(text):
            spoken.append({"role": "user", "text": text})
            continue
        if node.get("type") == "assistant":
            content = (node.get("message") or {}).get("content")
            texts = []
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                        texts.append(str(block["text"]))
            elif isinstance(content, str) and content.strip():
                texts.append(content)
            if texts:
                spoken.append({"role": "assistant", "text": "\n".join(texts)})
    return spoken


def recent_turns(session_id: str, count: int) -> dict:
    transcript = find_transcript(session_id)
    if not transcript or not transcript.exists():
        raise SystemExit(f"Transcript not found for session {session_id}")
    rows = read_jsonl(transcript)
    spoken = spoken_turns_from_chain(rows)
    if len(spoken) < count:
        for ancestor_id in ancestor_session_ids(rows, session_id):
            ancestor_path = find_transcript(ancestor_id)
            if not ancestor_path:
                continue
            spoken = spoken_turns_from_chain(read_jsonl(ancestor_path)) + spoken
            if len(spoken) >= count:
                break
    view = collect_session_view(transcript, None, include_ancestors=True)
    chosen = spoken[-count:] if count > 0 else spoken
    last_user = next((event["text"] for event in reversed(spoken) if event["role"] == "user"), "")
    return {
        "sessionId": session_id,
        "title": view["title"],
        "cwd": view["cwd"],
        "userTurns": view["userTurns"],
        "firstUser": view["firstUser"],
        "lastUser": clip_turn(last_user, 180),
        "turns": [
            {
                "role": event["role"],
                "text": clip_turn(event.get("text") or ""),
            }
            for event in chosen
        ],
    }


def cmd_recent(args) -> int:
    session_id = args.session
    if not session_id:
        binding = resolve_binding(args.cursor_chat)
        session_id = (binding or {}).get("sessionId")
    if not session_id:
        handoff = load_json(HANDOFF_FILE, {})
        session_id = handoff.get("sessionId")
    if not session_id:
        raise SystemExit("Need a session id, a bound chat, or a pending import.")
    print(json.dumps(recent_turns(session_id, args.turns), indent=2))
    return 0


def cmd_handoff(args) -> int:
    if not args.session:
        print(json.dumps(load_json(HANDOFF_FILE, {}) or {"pending": False}, indent=2))
        return 0
    transcript = find_transcript(args.session)
    if not transcript or not transcript.exists():
        raise SystemExit(f"Transcript not found for session {args.session}")
    rows = read_jsonl(transcript)
    cwd = latest_cwd(rows, transcript, args.session)
    payload = {
        "sessionId": args.session,
        "title": session_title(transcript, args.session),
        "cwd": cwd,
        "fromChatId": args.from_chat,
        "independent": bool(args.independent),
        "createdAt": iso_now(),
    }
    save_json(HANDOFF_FILE, payload)
    payload["recent"] = recent_turns(args.session, args.turns)
    payload["handoffFile"] = str(HANDOFF_FILE)
    print(json.dumps(payload, indent=2))
    return 0


def cmd_claim(args) -> int:
    if not args.cursor_chat:
        raise SystemExit("Claim needs the new Cursor chat id.")
    handoff = load_json(HANDOFF_FILE, None)
    if not handoff or not handoff.get("sessionId"):
        raise SystemExit("No pending Claude import.")
    if handoff.get("independent"):
        HANDOFF_FILE.unlink(missing_ok=True)
        print(
            json.dumps(
                {
                    "claimed": True,
                    "independent": True,
                    "shared": False,
                    "sessionId": handoff["sessionId"],
                    "cursorChatId": args.cursor_chat,
                },
                indent=2,
            )
        )
        return 0
    bind_args = argparse.Namespace(
        session=handoff["sessionId"],
        transcript=None,
        cwd=handoff.get("cwd"),
        cursor_chat=args.cursor_chat,
        replace=False,
    )
    result = cmd_bind(bind_args)
    HANDOFF_FILE.unlink(missing_ok=True)
    return result


def pending_turn_count(session_id: str, transcript: Path) -> int:
    pending = load_pending(session_id, transcript)
    return len([turn for turn in pending.get("turns") or [] if not turn.get("written")])


def write_remaining_bound_turns(cursor_chat: str) -> dict:
    catch_args = argparse.Namespace(cursor_chat=cursor_chat, cursor_transcript=None, dry_run=False)
    catch_result = catch_up_chat(catch_args)
    if not catch_result.get("shared"):
        return catch_result
    binding = resolve_binding(cursor_chat)
    transcript = Path(binding["transcript"])
    session_id = binding.get("sessionId") or transcript.stem
    pending_before = pending_turn_count(session_id, transcript)
    flushed = None
    conflict = pending_conflict(session_id, transcript)
    if catch_result.get("conflict"):
        return {
            "shared": True,
            "ready": False,
            "reason": "pendingConflict",
            "pendingConflict": catch_result,
            "catchUp": catch_result,
        }
    if conflict:
        return {
            "shared": True,
            "ready": False,
            "reason": "pendingConflict",
            "pendingConflict": conflict,
            "catchUp": catch_result,
        }
    if pending_before and ensure_writable(False, transcript):
        flushed = flush_pending(session_id, transcript, False, binding)
        if flushed.get("conflict"):
            return {
                "shared": True,
                "ready": False,
                "reason": "pendingConflict",
                "pendingConflict": flushed,
                "catchUp": catch_result,
            }
    pending_after = pending_turn_count(session_id, transcript)
    queued = int(catch_result.get("queued") or 0)
    ready = queued == 0 and pending_after == 0
    return {
        "shared": True,
        "ready": ready,
        "reason": None if ready else "turnsWaiting",
        "catchUp": catch_result,
        "flushed": flushed,
        "pendingTurns": pending_after,
    }


def cmd_bindings(_args) -> int:
    data = drop_stale_bindings(load_bindings())
    chats = []
    for chat_id, binding in (data.get("chats") or {}).items():
        if not cursor_chat_exists(chat_id):
            continue
        chats.append(
            {
                "cursorChatId": chat_id,
                "cursorTitle": cursor_chat_title(chat_id) or binding.get("title"),
                "title": binding.get("title"),
                "sessionId": binding.get("sessionId"),
                "cwd": binding.get("cwd"),
                "boundAt": binding.get("boundAt"),
                "autoPull": auto_pull_enabled(binding),
            }
        )
    chats.sort(key=lambda item: item.get("boundAt") or "", reverse=True)
    print(json.dumps({"chats": chats}, indent=2))
    return 0


def cmd_mark_titles(_args) -> int:
    data = drop_stale_bindings(load_bindings())
    marked = []
    for chat_id, binding in (data.get("chats") or {}).items():
        if not cursor_chat_exists(chat_id):
            continue
        marked.append(
            {
                "cursorChatId": chat_id,
                "cursorTitle": apply_bound_title(chat_id, binding.get("title")),
            }
        )
    print(json.dumps({"marked": marked}, indent=2))
    return 0


def cmd_unbind(args) -> int:
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat for the chat to unbind.")
    binding = resolve_binding(args.cursor_chat)
    write_result = None
    if binding:
        write_result = write_remaining_bound_turns(args.cursor_chat)
        if not write_result.get("ready"):
            print(
                json.dumps(
                    {
                        "unbound": False,
                        "shared": True,
                        "cursorChatId": args.cursor_chat,
                        "write": write_result,
                    },
                    indent=2,
                )
            )
            return 2
    cursor_title = None
    if cursor_chat_exists(args.cursor_chat):
        cursor_title = clear_bound_title(args.cursor_chat, (binding or {}).get("title"))
    data = load_bindings()
    removed = data["chats"].pop(args.cursor_chat, None)
    active = data.get("active") or {}
    if active.get("cursorChatId") == args.cursor_chat:
        remaining = next(iter(data["chats"].values()), None)
        data["active"] = remaining
    save_json(BIND_FILE, data)
    print(
        json.dumps(
            {
                "unbound": True,
                "previous": removed,
                "shared": False,
                "cursorChatId": args.cursor_chat,
                "cursorTitle": cursor_title,
                "write": write_result,
            },
            indent=2,
        )
    )
    return 0


def events_from_chain(chain: list[dict], rows: list[dict], image_dir: Path | None, image_count: int, tool_count: int) -> tuple[list[dict], int, int]:
    events = []
    pending_tools = {}

    def add_images(blocks, prefix):
        nonlocal image_count
        paths = []
        for block in blocks:
            image_count += 1
            if image_dir:
                saved = save_image_block(block, image_dir, f"{prefix}-{image_count:03d}")
                if saved:
                    paths.append(saved)
        return paths

    for node in chain:
        if node.get("isSidechain"):
            continue
        text, images = user_text_and_images(node)
        if text and is_summary(text):
            events.append({"role": "summary", "text": text, "timestamp": node.get("timestamp"), "uuid": node.get("uuid")})
            continue
        if node.get("type") == "user" and (node.get("origin") or {}).get("kind") == "human" and text and not is_noise(text):
            events.append(
                {
                    "role": "user",
                    "text": text,
                    "timestamp": node.get("timestamp"),
                    "uuid": node.get("uuid"),
                    "images": add_images(images, "user") if images else [],
                }
            )
            continue
        if node.get("type") == "user":
            content = (node.get("message") or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    tool_id = block.get("tool_use_id")
                    result_images = []
                    result_text = []
                    raw = block.get("content")
                    if isinstance(raw, str):
                        result_text.append(raw)
                    elif isinstance(raw, list):
                        for item in raw:
                            if isinstance(item, dict) and item.get("type") == "image":
                                result_images.append(item)
                            elif isinstance(item, dict) and item.get("type") == "text":
                                result_text.append(str(item.get("text") or ""))
                            elif isinstance(item, str):
                                result_text.append(item)
                    saved = add_images(result_images, "tool") if result_images else []
                    if tool_id in pending_tools:
                        pending_tools[tool_id]["result"] = "\n".join(result_text).strip()
                        pending_tools[tool_id]["images"] = saved
            continue
        if node.get("type") == "assistant":
            content = (node.get("message") or {}).get("content") or []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text"):
                    events.append(
                        {
                            "role": "assistant",
                            "text": str(block["text"]),
                            "model": (node.get("message") or {}).get("model"),
                            "timestamp": node.get("timestamp"),
                            "uuid": node.get("uuid"),
                        }
                    )
                elif block.get("type") == "tool_use":
                    tool_count += 1
                    event = {
                        "role": "tool",
                        "name": block.get("name"),
                        "input": block.get("input") or {},
                        "timestamp": node.get("timestamp"),
                        "uuid": block.get("id") or node.get("uuid"),
                        "result": None,
                        "images": [],
                    }
                    events.append(event)
                    if block.get("id"):
                        pending_tools[str(block["id"])] = event

    for row in rows:
        if row.get("type") != "user":
            continue
        content = (row.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = block.get("tool_use_id")
            pending = pending_tools.get(str(tool_id)) if tool_id else None
            if not pending or pending.get("result"):
                continue
            result_images = []
            result_text = []
            raw = block.get("content")
            if isinstance(raw, str):
                result_text.append(raw)
            elif isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("type") == "image":
                        result_images.append(item)
                    elif isinstance(item, dict) and item.get("type") == "text":
                        result_text.append(str(item.get("text") or ""))
                    elif isinstance(item, str):
                        result_text.append(item)
            pending["result"] = "\n".join(result_text).strip()
            pending["images"] = add_images(result_images, "tool") if result_images else []

    queued = []
    for row in rows:
        if row.get("type") == "attachment" and (row.get("attachment") or {}).get("type") == "queued_command":
            origin = ((row.get("attachment") or {}).get("origin") or {})
            prompt = (row.get("attachment") or {}).get("prompt")
            if origin.get("kind") == "human" and prompt:
                queued.append(
                    {
                        "role": "user",
                        "text": str(prompt),
                        "timestamp": (row.get("attachment") or {}).get("timestamp"),
                        "uuid": row.get("uuid"),
                        "images": [],
                    }
                )
    if queued:
        events.extend(queued)
        events.sort(key=lambda event: str(event.get("timestamp") or ""))
    return events, image_count, tool_count


def side_branch_users(rows: list[dict], chain: list[dict]) -> list[str]:
    chain_ids = {node.get("uuid") for node in chain}
    missed = []
    for row in rows:
        if row.get("uuid") in chain_ids:
            continue
        if row.get("type") != "user" or (row.get("origin") or {}).get("kind") != "human":
            continue
        text, _images = user_text_and_images(row)
        if text and not is_noise(text) and not is_summary(text):
            missed.append(text[:180])
    return missed


def collect_session_view(transcript: Path, image_dir: Path | None, include_ancestors: bool = True) -> dict:
    rows = read_jsonl(transcript)
    session_id = transcript.stem
    for row in rows:
        if row.get("sessionId"):
            session_id = str(row["sessionId"])
            break
    chain = current_chain(rows)
    events, image_count, tool_count = events_from_chain(chain, rows, image_dir, 0, 0)
    continued_from = []
    if include_ancestors:
        ancestor_events = []
        seen_uuids = {event.get("uuid") for event in events if event.get("uuid")}
        for ancestor_id in ancestor_session_ids(rows, session_id):
            ancestor_path = find_transcript(ancestor_id)
            if not ancestor_path:
                continue
            ancestor_rows = read_jsonl(ancestor_path)
            ancestor_chain = current_chain(ancestor_rows)
            extracted, image_count, tool_count = events_from_chain(
                ancestor_chain, ancestor_rows, image_dir, image_count, tool_count
            )
            added = 0
            for event in extracted:
                uid = event.get("uuid")
                if uid and uid in seen_uuids:
                    continue
                if uid:
                    seen_uuids.add(uid)
                ancestor_events.append(event)
                added += 1
            if added:
                continued_from.append({"sessionId": ancestor_id, "events": added, "transcript": str(ancestor_path)})
        if ancestor_events:
            first_current = next((event.get("timestamp") for event in events if event.get("timestamp")), None)
            if first_current:
                ancestor_events = [
                    event
                    for event in ancestor_events
                    if not event.get("timestamp") or str(event.get("timestamp")) < str(first_current) or event.get("role") == "summary"
                ]
            ancestor_events.sort(key=lambda event: str(event.get("timestamp") or ""))
            events = ancestor_events + events

    user_turns = [event for event in events if event["role"] == "user"]
    assistant_turns = [event for event in events if event["role"] == "assistant"]
    context = session_context(transcript, session_id)
    return {
        "sessionId": session_id,
        "title": session_title(transcript, session_id),
        "transcript": str(transcript),
        "cwd": latest_cwd(rows, transcript, session_id, chain),
        "userTurns": len(user_turns),
        "assistantReplies": len(assistant_turns),
        "toolCalls": tool_count,
        "images": image_count,
        "firstUser": user_turns[0]["text"][:180] if user_turns else "",
        "lastUser": user_turns[-1]["text"][:180] if user_turns else "",
        "continuedFrom": continued_from,
        "sideBranchUserTurns": side_branch_users(rows, chain),
        "memoryDir": context["memoryDir"],
        "memoryFiles": context["memoryFiles"],
        "fileHistoryDir": context["fileHistoryDir"],
        "fileHistoryFiles": context["fileHistoryFiles"],
        "desktopMeta": context["desktopMeta"],
        "events": events,
    }


def write_view(view: dict, out_file: Path) -> None:
    lines = [
        f"# {view['title']}",
        "",
        f"- Session: {view['sessionId']}",
        f"- Working directory: {view['cwd']}",
        f"- User turns: {view['userTurns']}",
        f"- Assistant replies: {view['assistantReplies']}",
        f"- Tool calls: {view['toolCalls']}",
        f"- Images: {view['images']}",
        f"- First user message: {view['firstUser']}",
        f"- Last user message: {view['lastUser']}",
    ]
    if view.get("continuedFrom"):
        joined = "; ".join(f"{item['sessionId']} ({item['events']} events)" for item in view["continuedFrom"])
        lines.append(f"- Continued from earlier session files: {joined}")
    if view.get("sideBranchUserTurns"):
        lines.append(f"- Side-branch user turns not on the current chain: {len(view['sideBranchUserTurns'])}")
    if view.get("memoryDir"):
        lines.append(f"- Memory: {view['memoryDir']}")
    if view.get("fileHistoryDir"):
        lines.append(f"- File history: {view['fileHistoryDir']} ({view.get('fileHistoryFiles') or 0} files)")
    lines.append("")
    for event in view["events"]:
        role = event["role"]
        if role == "summary":
            lines += ["## Earlier conversation summary", "", event["text"], ""]
        elif role == "user":
            lines += ["## User", "", event["text"], ""]
            for image in event.get("images") or []:
                lines += [f"![user image]({image})", ""]
        elif role == "tool":
            lines += [f"## Tool: {event.get('name')}", "", "```json", json.dumps(event.get("input") or {}, indent=2), "```", ""]
            if event.get("result"):
                result = event["result"]
                if len(result) > 4000:
                    result = result[:4000] + "\n...[truncated]"
                lines += [result, ""]
            for image in event.get("images") or []:
                lines += [f"![tool image]({image})", ""]
        else:
            model = event.get("model") or "assistant"
            lines += [f"## Assistant ({model})", "", event["text"], ""]
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text("\n".join(lines), encoding="utf-8")


def cmd_events(args) -> int:
    binding = resolve_binding(args.cursor_chat)
    transcript = Path(args.transcript) if args.transcript else None
    if not transcript and args.session:
        transcript = find_transcript(args.session)
    if not transcript and binding:
        transcript = Path(binding["transcript"])
    if not transcript or not transcript.exists():
        raise SystemExit("No transcript selected.")
    out_dir = Path(args.out_dir) if args.out_dir else Path(os.environ.get("TEMP", ".")) / f"claude-shared-{transcript.stem}"
    image_dir = out_dir / "images"
    view = collect_session_view(transcript, image_dir, include_ancestors=not args.no_ancestors)
    out_dir.mkdir(parents=True, exist_ok=True)
    events_file = out_dir / "events.json"
    events_file.write_text(json.dumps(view, indent=2), encoding="utf-8")
    summary = {key: view[key] for key in view if key != "events"}
    summary["eventsFile"] = str(events_file)
    summary["imageDir"] = str(image_dir)
    summary["eventCount"] = len(view["events"])
    print(json.dumps(summary, indent=2))
    return 0


def cmd_read(args) -> int:
    binding = resolve_binding(args.cursor_chat)
    transcript = Path(args.transcript) if args.transcript else None
    if not transcript and args.session:
        transcript = find_transcript(args.session)
    if not transcript and binding:
        transcript = Path(binding["transcript"])
    if not transcript or not transcript.exists():
        raise SystemExit("No transcript selected.")
    out_dir = Path(args.out_dir) if args.out_dir else Path(os.environ.get("TEMP", ".")) / f"claude-shared-{transcript.stem}"
    image_dir = out_dir / "images"
    view = collect_session_view(transcript, image_dir, include_ancestors=not args.no_ancestors)
    view_file = out_dir / "chat.md"
    write_view(view, view_file)
    summary = {key: view[key] for key in view if key != "events"}
    summary["viewFile"] = str(view_file)
    summary["imageDir"] = str(image_dir)
    print(json.dumps(summary, indent=2))
    return 0


def backup_transcript(transcript: Path, session_id: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = transcript.parent / "cursor-handoff-backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{session_id}-{stamp}.jsonl"
    shutil.copy2(transcript, dest)
    return dest


def base_fields(session_id: str, cwd: str, timestamp: str) -> dict:
    return {
        "isSidechain": False,
        "userType": "external",
        "entrypoint": "claude-desktop",
        "cwd": cwd,
        "sessionId": session_id,
        "version": "2.1.358",
        "gitBranch": "HEAD",
        "dataFlowOn": True,
        "timestamp": timestamp,
    }


def usage_stub() -> dict:
    return {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 0,
        "output_tokens_details": {"thinking_tokens": 0},
        "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0},
        "service_tier": "standard",
        "cache_creation": {"ephemeral_1h_input_tokens": 0, "ephemeral_5m_input_tokens": 0},
        "inference_geo": "",
        "iterations": [],
        "speed": "standard",
        "fallback_credit": None,
    }


def assistant_record(parent: str, session_id: str, cwd: str, timestamp: str, content: list, stop_reason: str) -> dict:
    row = {
        "parentUuid": parent,
        "message": {
            "id": "msg_" + uuid.uuid4().hex,
            "type": "message",
            "role": "assistant",
            "model": "cursor-grok-4.7",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": usage_stub(),
            "stop_details": None,
        },
        "apiBlockIndex": 0,
        "requestRef": str(uuid.uuid4()),
        "requestedModel": "cursor-grok-4.7",
        "promptCacheRequested": "1h",
        "type": "assistant",
        "uuid": new_id(),
        "effort": "medium",
        "perTurnEffort": "medium",
        "madeBy": "model",
    }
    row.update(base_fields(session_id, cwd, timestamp))
    return row


def map_tool_name(name: str) -> str:
    return TOOL_MAP.get(name, name)


def map_tool_input(name: str, tool_input: dict) -> dict:
    mapped = dict(tool_input or {})
    if name in {"StrReplace", "Edit"}:
        if "path" in mapped and "file_path" not in mapped:
            mapped["file_path"] = mapped.pop("path")
        mapped.setdefault("replace_all", False)
    if name == "Write" and "path" in mapped and "file_path" not in mapped:
        mapped["file_path"] = mapped.pop("path")
        if "contents" in mapped and "content" not in mapped:
            mapped["content"] = mapped.pop("contents")
    if name == "Shell" and "command" in mapped:
        mapped.setdefault("description", mapped.get("description") or "Cursor shell command")
    return mapped


def update_desktop_cwd(session_id: str, cwd: str) -> str | None:
    meta_path = find_desktop_meta(session_id)
    if not meta_path:
        return None
    target = PROJECTS_ROOT / project_name_for_cwd(cwd) / f"{session_id}.jsonl"
    if not target.exists():
        return str(meta_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["cwd"] = cwd
    folder = meta.get("folderPlace") or {}
    folder["cwd"] = cwd
    folder["realPath"] = cwd
    meta["folderPlace"] = folder
    repos = list(meta.get("writtenRepositories") or [])
    if cwd not in repos:
        repos.append(cwd)
    meta["writtenRepositories"] = repos
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return str(meta_path)


def resolve_write_target(args) -> tuple[dict | None, Path, str, str | None]:
    cursor_chat = getattr(args, "cursor_chat", None)
    transcript = Path(args.transcript) if getattr(args, "transcript", None) else None
    session_id = getattr(args, "session", None)
    cwd = getattr(args, "cwd", None)
    allow_copy = bool(getattr(args, "allow_copy", False))
    if transcript and allow_copy and is_copy_transcript(transcript):
        session_id = session_id or transcript.stem
        return None, transcript, session_id, cwd
    if not cursor_chat:
        raise SystemExit("Pass --cursor-chat for the bound Cursor chat.")
    binding = resolve_binding(cursor_chat)
    if not binding:
        raise SystemExit("This Cursor chat is not bound to a Claude session.")
    if session_id and session_id != binding.get("sessionId"):
        raise SystemExit("That Claude session is not bound to this Cursor chat.")
    if transcript and Path(binding["transcript"]).resolve() != transcript.resolve():
        raise SystemExit("That transcript is not bound to this Cursor chat.")
    session_id = binding.get("sessionId") or Path(binding["transcript"]).stem
    transcript = find_transcript(session_id) or Path(binding["transcript"])
    if str(transcript) != binding.get("transcript"):
        binding["transcript"] = str(transcript)
        data = load_bindings()
        stored = data.get("chats", {}).get(cursor_chat)
        if stored:
            stored["transcript"] = str(transcript)
            if (data.get("active") or {}).get("cursorChatId") == cursor_chat:
                data["active"]["transcript"] = str(transcript)
            save_json(BIND_FILE, data)
    cwd = cwd or binding.get("cwd")
    if not transcript.exists():
        raise SystemExit("No transcript selected.")
    return binding, transcript, session_id, cwd


def write_turn_to_transcript(transcript: Path, session_id: str, cwd: str | None, turn: dict, copy_write: bool, binding: dict | None) -> dict:
    assistant_text = claude_assistant_text(turn.get("assistant") or "")

    rows = read_jsonl(transcript)
    nodes, children, last_prompt = index_nodes(rows)
    if not last_prompt or not last_prompt.get("leafUuid"):
        raise SystemExit("No last-prompt leafUuid found.")
    parent = newest_tip(nodes, children, last_prompt)
    if not parent:
        raise SystemExit("Could not find the current transcript tip.")
    if not cwd:
        cwd = latest_cwd(rows, transcript, session_id) or os.getcwd()

    backup = None if copy_write else backup_transcript(transcript, session_id)
    written = []
    offset = 0
    prompt_id = new_id()
    user_uuid = new_id()
    user_content = []
    for image_path in turn.get("userImages") or []:
        path = Path(image_path)
        if path.exists():
            user_content.append(image_block_from_file(path))
    user_content.append({"type": "text", "text": str(turn["user"])}) if user_content else None
    user_message_content = user_content if user_content and user_content[0].get("type") == "image" else str(turn["user"])
    if isinstance(user_message_content, list):
        if not any(block.get("type") == "text" for block in user_message_content):
            user_message_content.append({"type": "text", "text": str(turn["user"])})
    user_row = {
        "parentUuid": parent,
        "promptId": prompt_id,
        "type": "user",
        "message": {"role": "user", "content": user_message_content},
        "uuid": user_uuid,
        "permissionMode": "auto",
        "origin": {"kind": "human"},
        "promptSource": "sdk",
        "sentAtMs": int(time.time() * 1000),
        "turnOrigin": "human",
        "turnPromptId": prompt_id,
        "clientPlatform": "desktop_app",
        "turnAttributionKey": user_uuid,
    }
    user_row.update(base_fields(session_id, cwd, iso_now(offset)))
    written.append(user_row)
    parent = user_uuid
    offset += 1

    for tool in tools_for_claude(turn):
        tool_id = "toolu_" + uuid.uuid4().hex[:24]
        claude_name = map_tool_name(str(tool.get("name") or "Read"))
        tool_input = map_tool_input(str(tool.get("name") or ""), tool.get("input") or {})
        tool_row = assistant_record(
            parent,
            session_id,
            cwd,
            iso_now(offset),
            [{"type": "tool_use", "id": tool_id, "name": claude_name, "input": tool_input}],
            "tool_use",
        )
        written.append(tool_row)
        parent = tool_row["uuid"]
        offset += 1
        result_content = []
        for image_path in tool.get("resultImages") or []:
            path = Path(image_path)
            if path.exists():
                result_content.append(image_block_from_file(path))
        result_text = str(tool.get("result") or "")
        if result_text:
            result_content.append({"type": "text", "text": result_text})
        if not result_content:
            result_content = result_text or "Tool completed."
        result_uuid = new_id()
        result_row = {
            "parentUuid": parent,
            "promptId": prompt_id,
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"tool_use_id": tool_id, "type": "tool_result", "content": result_content}],
            },
            "uuid": result_uuid,
            "sourceToolAssistantUUID": tool_row["uuid"],
        }
        result_row.update(base_fields(session_id, cwd, iso_now(offset)))
        written.append(result_row)
        parent = result_uuid
        offset += 1

    assistant_row = assistant_record(
        parent,
        session_id,
        cwd,
        iso_now(offset),
        [{"type": "text", "text": assistant_text}],
        "end_turn",
    )
    written.append(assistant_row)
    written.append(
        {
            "type": "last-prompt",
            "lastPrompt": str(turn["user"]),
            "leafUuid": assistant_row["uuid"],
            "sessionId": session_id,
        }
    )
    append_jsonl(transcript, written)
    meta_path = None if copy_write else update_desktop_cwd(session_id, cwd)
    if binding and not copy_write:
        binding["cwd"] = cwd
        data = load_bindings()
        if binding.get("cursorChatId"):
            data["chats"][binding["cursorChatId"]] = binding
        data["active"] = binding
        save_json(BIND_FILE, data)
    return {
        "sessionId": session_id,
        "transcript": str(transcript),
        "cwd": cwd,
        "appendedRecords": len(written),
        "leafUuid": assistant_row["uuid"],
        "backup": str(backup) if backup else None,
        "desktopMeta": meta_path,
        "copyWrite": copy_write,
    }


def flush_pending(session_id: str, transcript: Path, copy_write: bool, binding: dict | None, allow_conflict: bool = False) -> dict:
    pending, skipped = reconcile_pending(session_id, transcript)
    waiting = [turn for turn in pending.get("turns") or [] if not turn.get("written")]
    if not waiting:
        save_pending(session_id, transcript, pending)
        return {
            "flushed": 0,
            "skippedDuplicates": skipped,
            "pendingTurns": 0,
            "pendingFileDeleted": not pending_file(session_id, transcript).exists(),
            "leafUuid": current_leaf(transcript),
        }
    conflict = pending_conflict(session_id, transcript)
    if conflict and not allow_conflict:
        return conflict
    flushed = 0
    skipped_marked = 0
    last_leaf = pending.get("expectedLeafUuid")
    for item in waiting:
        turn = item.get("turn") or {}
        if skips_claude_write(turn):
            item["written"] = True
            item["skippedWriteBack"] = True
            skipped_marked += 1
            pending["turns"] = waiting
            save_pending(session_id, transcript, pending)
            continue
        result = write_turn_to_transcript(
            transcript,
            session_id,
            item.get("cwd") or (binding or {}).get("cwd"),
            turn,
            copy_write,
            binding,
        )
        item["written"] = True
        item["leafUuid"] = result["leafUuid"]
        last_leaf = result["leafUuid"]
        flushed += 1
        pending["expectedLeafUuid"] = last_leaf
        pending["turns"] = waiting
        save_pending(session_id, transcript, pending)
    pending["expectedLeafUuid"] = last_leaf
    pending["turns"] = waiting
    save_pending(session_id, transcript, pending)
    return {
        "flushed": flushed,
        "skippedDuplicates": skipped,
        "skippedWriteBack": skipped_marked,
        "pendingTurns": 0,
        "pendingFileDeleted": not pending_file(session_id, transcript).exists(),
        "leafUuid": last_leaf,
    }


def cmd_append(args) -> int:
    binding, transcript, session_id, cwd = resolve_write_target(args)
    copy_write = args.allow_copy and is_copy_transcript(transcript)
    turn = load_json(Path(args.turn_file))
    if not turn or not turn.get("user") or "assistant" not in turn:
        raise SystemExit("Turn file needs user and assistant text.")
    if skips_claude_write(turn):
        print(
            json.dumps(
                {
                    "sessionId": session_id,
                    "transcript": str(transcript),
                    "skippedWriteBack": True,
                    "writeBack": False,
                    "advice": "This turn is marked not to write back to Claude.",
                },
                indent=2,
            )
        )
        return 0

    force_queue = bool(getattr(args, "queue", False))
    writable = False if force_queue else ensure_writable(args.allow_copy, transcript)
    if not writable:
        queued = queue_turn(session_id, transcript, turn, cwd, args.cursor_chat)
        queued["mayQuitDesktopToWrite"] = load_settings().get("mayQuitDesktopToWrite")
        if queued["mayQuitDesktopToWrite"] is None:
            queued["needsPermission"] = True
            queued["advice"] = (
                "Claude Desktop is still open. Ask once whether Cursor may close it to write. "
                "Until then the turn stays queued."
            )
        print(json.dumps(queued, indent=2))
        return 0

    transcript = bring_transcript_current(session_id, transcript)
    flushed = flush_pending(session_id, transcript, copy_write, binding, allow_conflict=bool(getattr(args, "allow_conflict", False)))
    if flushed.get("conflict"):
        print(json.dumps(flushed, indent=2))
        return 2
    if transcript_has_turn(transcript, turn):
        print(
            json.dumps(
                {
                    "sessionId": session_id,
                    "transcript": str(transcript),
                    "alreadyWritten": True,
                    "leafUuid": current_leaf(transcript),
                    "flushedPending": flushed,
                },
                indent=2,
            )
        )
        return 0
    result = write_turn_to_transcript(transcript, session_id, cwd, turn, copy_write, binding)
    result["flushedPending"] = flushed
    print(json.dumps(result, indent=2))
    return 0


def cmd_flush(args) -> int:
    binding, transcript, session_id, _cwd = resolve_write_target(args)
    copy_write = args.allow_copy and is_copy_transcript(transcript)
    if not ensure_writable(args.allow_copy, transcript):
        pending = load_pending(session_id, transcript)
        print(
            json.dumps(
                {
                    "flushed": 0,
                    "pendingTurns": len(pending.get("turns") or []),
                    "canWrite": False,
                    "mayQuitDesktopToWrite": load_settings().get("mayQuitDesktopToWrite"),
                    "advice": "Claude Desktop is still open. Queued turns will write back automatically after Desktop is fully quit.",
                },
                indent=2,
            )
        )
        return 0
    transcript = bring_transcript_current(session_id, transcript)
    result = flush_pending(
        session_id,
        transcript,
        copy_write,
        binding,
        allow_conflict=bool(getattr(args, "allow_conflict", False)),
    )
    print(json.dumps(result, indent=2))
    return 2 if result.get("conflict") else 0


def cmd_pending(args) -> int:
    _binding, transcript, session_id, _cwd = resolve_write_target(args)
    pending = load_pending(session_id, transcript)
    waiting = [turn for turn in pending.get("turns") or [] if not turn.get("written")]
    payload = {
        "sessionId": session_id,
        "pendingTurns": len(waiting),
        "pendingFile": str(pending_file(session_id, transcript)) if waiting else None,
        "expectedLeafUuid": pending.get("expectedLeafUuid"),
        "currentLeafUuid": current_leaf(transcript),
        "turns": [{"id": turn.get("id"), "queuedAt": turn.get("queuedAt"), "user": (turn.get("turn") or {}).get("user")} for turn in waiting],
    }
    conflict = pending_conflict(session_id, transcript)
    if conflict:
        payload["conflict"] = conflict
    print(json.dumps(payload, indent=2))
    return 0


def cmd_permission(args) -> int:
    settings = load_settings()
    if args.allow_quit is not None:
        value = str(args.allow_quit).strip().lower()
        if value in {"yes", "true", "1"}:
            settings["mayQuitDesktopToWrite"] = True
        elif value in {"no", "false", "0"}:
            settings["mayQuitDesktopToWrite"] = False
        elif value in {"ask", "unset", "none"}:
            settings["mayQuitDesktopToWrite"] = None
        else:
            raise SystemExit("Use --allow-quit yes, no, or ask.")
        save_settings(settings)
    print(json.dumps({"mayQuitDesktopToWrite": settings.get("mayQuitDesktopToWrite")}, indent=2))
    return 0


def cursor_chat_busy(cursor_chat: str | None) -> bool | None:
    if not cursor_chat:
        return None
    script = Path(__file__).with_name("append_claude_turns.js")
    result = hidden_run(
        ["node", str(script), "--cursor-chat", cursor_chat, "--print-busy"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None
    if "busy" not in payload:
        return None
    return bool(payload.get("busy"))


def live_turns_for_binding(binding: dict, cursor_transcript: Path) -> list[dict]:
    turns = cursor_turns_from_transcript(cursor_transcript)
    start = binding.get("cursorTurnsAtBind")
    if isinstance(start, int) and start >= 0:
        selected = turns[start:]
    else:
        selected = [turn for turn in turns if turn.get("live")]
    ready = []
    busy = None
    for index, turn in enumerate(selected):
        if not turn_has_user(turn):
            continue
        if turn_has_reply(turn):
            ready.append(turn)
            continue
        latest = index == len(selected) - 1
        if latest:
            if busy is None:
                busy = cursor_chat_busy(binding.get("cursorChatId"))
            if busy:
                continue
        ready.append(turn)
    return ready


def catch_up_chat(args) -> dict:
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat for the bound Cursor chat.")
    binding = resolve_binding(args.cursor_chat)
    if not binding:
        return {"shared": False, "written": 0, "queued": 0, "skipped": 0}
    hinted = args.cursor_transcript or binding.get("cursorTranscript")
    session_id = binding.get("sessionId") or Path(binding["transcript"]).stem
    transcript = find_transcript(session_id) or Path(binding["transcript"])
    if str(transcript) != binding.get("transcript"):
        binding["transcript"] = str(transcript)
    cursor_transcript = wait_for_cursor_transcript(
        args.cursor_chat,
        hinted,
        claude_transcript=transcript,
        await_new_turn=bool(getattr(args, "await_turn", False)),
    )
    if not cursor_transcript:
        raise SystemExit("Could not find this Cursor chat's transcript.")
    cwd = binding.get("cwd")
    turns = live_turns_for_binding(binding, cursor_transcript)
    planned = []
    skipped = []
    for turn in turns:
        if skips_claude_write(turn):
            skipped.append({"user": turn.get("user"), "reason": "sidebar"})
            continue
        if turn_written_to_claude(transcript, turn):
            skipped.append({"user": turn.get("user"), "reason": "alreadyWritten"})
            continue
        planned.append(turn)
    latest_live = finished_live_turns(cursor_transcript)
    latest_turn = latest_live[-1] if latest_live else None
    latest_written = bool(latest_turn and turn_written_to_claude(transcript, latest_turn))
    if args.dry_run:
        return {
            "shared": True,
            "dryRun": True,
            "sessionId": session_id,
            "cursorChatId": args.cursor_chat,
            "transcript": str(transcript),
            "cursorTranscript": str(cursor_transcript),
            "wouldWrite": [{"user": turn.get("user"), "assistant": turn.get("assistant")} for turn in planned],
            "skipped": skipped,
            "latestLiveUser": (latest_turn or {}).get("user"),
            "latestLiveWritten": latest_written,
        }

    if str(transcript) != (resolve_binding(args.cursor_chat) or {}).get("transcript"):
        data = load_bindings()
        stored = data.get("chats", {}).get(args.cursor_chat)
        if stored:
            stored["transcript"] = str(transcript)
            if (data.get("active") or {}).get("cursorChatId") == args.cursor_chat:
                data["active"]["transcript"] = str(transcript)
            save_json(BIND_FILE, data)

    written = []
    queued = []
    copy_write = False
    aligned = False
    for turn in planned:
        writable = ensure_writable(False, transcript)
        if not writable and load_settings().get("mayQuitDesktopToWrite") is True:
            writable = ensure_writable(False, transcript)
        if not writable:
            queued.append(queue_turn(session_id, transcript, turn, cwd, args.cursor_chat))
            continue
        if not aligned:
            transcript = bring_transcript_current(session_id, transcript)
            aligned = True
            if turn_written_to_claude(transcript, turn):
                skipped.append({"user": turn.get("user"), "reason": "alreadyWritten"})
                continue
        flushed = flush_pending(session_id, transcript, copy_write, binding)
        if flushed.get("conflict"):
            return {"shared": True, "conflict": True, "ready": False, **flushed}
        if turn_written_to_claude(transcript, turn):
            skipped.append({"user": turn.get("user"), "reason": "alreadyWritten"})
            continue
        result = write_turn_to_transcript(transcript, session_id, cwd, turn, copy_write, binding)
        written.append({"user": turn.get("user"), "leafUuid": result.get("leafUuid")})
    pending_left = pending_turn_count(session_id, transcript)
    if pending_left and ensure_writable(False, transcript):
        flushed = flush_pending(session_id, transcript, copy_write, binding)
        if flushed.get("conflict"):
            return {"shared": True, "conflict": True, "ready": False, **flushed}
        pending_left = pending_turn_count(session_id, transcript)
        if not pending_left:
            queued = []
    latest_live = finished_live_turns(cursor_transcript)
    latest_turn = latest_live[-1] if latest_live else None
    latest_written = bool(latest_turn and turn_written_to_claude(transcript, latest_turn))
    return {
        "shared": True,
        "sessionId": session_id,
        "cursorChatId": args.cursor_chat,
        "written": written,
        "queued": len(queued),
        "skipped": skipped,
        "latestLiveUser": (latest_turn or {}).get("user"),
        "latestLiveWritten": latest_written,
        "claudeDesktopAppRunning": desktop_app_running(),
    }


def cmd_catch_up(args) -> int:
    result = catch_up_chat(args)
    print(json.dumps(result, indent=2))
    if result.get("conflict"):
        return 2
    if (
        result.get("shared")
        and result.get("latestLiveUser")
        and not result.get("latestLiveWritten")
        and not result.get("queued")
        and not result.get("dryRun")
    ):
        return 3
    return 0


def cmd_sync(args) -> int:
    binding, transcript, session_id, _cwd = resolve_write_target(args)
    payload = {
        "canWrite": can_write(),
        "mayQuitDesktopToWrite": load_settings().get("mayQuitDesktopToWrite"),
        "pendingTurns": 0,
        "flushed": None,
    }
    if transcript and transcript.exists() and session_id:
        pending = load_pending(session_id, transcript)
        payload["pendingTurns"] = len([turn for turn in pending.get("turns") or [] if not turn.get("written")])
        conflict = pending_conflict(session_id, transcript)
        if conflict:
            payload["pendingConflict"] = conflict
        elif payload["pendingTurns"] and ensure_writable(args.allow_copy, transcript):
            payload["flushed"] = flush_pending(
                session_id,
                transcript,
                args.allow_copy and is_copy_transcript(transcript),
                binding,
            )
            payload["pendingTurns"] = 0
            payload["canWrite"] = can_write() or (args.allow_copy and is_copy_transcript(transcript))
    if not payload["canWrite"] and payload["mayQuitDesktopToWrite"] is None and payload["pendingTurns"]:
        payload["needsPermission"] = True
    print(json.dumps(payload, indent=2))
    return 2 if payload.get("pendingConflict") else 0


def cmd_context(args) -> int:
    binding = resolve_binding(args.cursor_chat)
    transcript = Path(args.transcript) if args.transcript else None
    session_id = args.session
    if binding:
        transcript = transcript or Path(binding["transcript"])
        session_id = session_id or binding.get("sessionId")
    if not transcript and session_id:
        transcript = find_transcript(session_id)
    if not transcript or not transcript.exists():
        raise SystemExit("No transcript selected.")
    session_id = session_id or transcript.stem
    rows = read_jsonl(transcript)
    chain = current_chain(rows)
    payload = {
        "sessionId": session_id,
        "title": session_title(transcript, session_id),
        "transcript": str(transcript),
        "cwd": latest_cwd(rows, transcript, session_id, chain),
        "continuedFrom": ancestor_session_ids(rows, session_id),
        "sideBranchUserTurns": side_branch_users(rows, chain),
    }
    payload.update(session_context(transcript, session_id))
    print(json.dumps(payload, indent=2))
    return 0


def cmd_sync_cwd(args) -> int:
    binding, _transcript, session_id, bound_cwd = resolve_write_target(args)
    cwd = args.cwd or bound_cwd or (binding or {}).get("cwd")
    if not session_id or not cwd:
        raise SystemExit("Need session and cwd.")
    if not can_write() and not args.allow_copy:
        raise SystemExit("Claude Desktop is still open. Fully quit Claude Desktop before updating its session record.")
    meta_path = update_desktop_cwd(session_id, cwd)
    print(json.dumps({"sessionId": session_id, "cwd": cwd, "desktopMeta": meta_path}, indent=2))
    return 0


def remember_binding_fields(cursor_chat: str, fields: dict) -> None:
    data = load_bindings()
    stored = (data.get("chats") or {}).get(cursor_chat)
    if not stored:
        return
    stored.update(fields)
    if (data.get("active") or {}).get("cursorChatId") == cursor_chat:
        data["active"].update(fields)
    save_json(BIND_FILE, data)


def claude_pull_marker(transcript: Path) -> dict:
    stat = transcript.stat()
    return {
        "claudeMtimeNs": stat.st_mtime_ns,
        "claudeSize": stat.st_size,
        "claudeOffset": stat.st_size,
        "lastPulledLeaf": current_leaf(transcript),
        "transcript": str(transcript),
    }


def cursor_history_ids(cursor_chat: str) -> dict:
    script = Path(__file__).with_name("append_claude_turns.js")
    result = hidden_run(
        ["node", str(script), "--cursor-chat", cursor_chat, "--print-history"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise SystemExit((result.stderr or result.stdout or "Could not read this Cursor chat's history.").strip())
    history = json.loads(result.stdout or "{}")
    if not history.get("turnIds") or not history.get("promptIds"):
        raise SystemExit("Could not read this Cursor chat's history.")
    return history


def read_jsonl_tail(path: Path, offset: int) -> list[dict]:
    rows = []
    with path.open("rb") as handle:
        if offset > 0:
            handle.seek(offset)
        data = handle.read().decode("utf-8")
    for line in data.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def chain_after_leaf(rows: list[dict], leaf: str | None) -> list[dict] | None:
    nodes = {str(row["uuid"]): row for row in rows if row.get("uuid")}
    tip = None
    for row in rows:
        if row.get("type") == "last-prompt" and row.get("leafUuid"):
            tip = str(row["leafUuid"])
    if not tip:
        for row in reversed(rows):
            if row.get("uuid"):
                tip = str(row["uuid"])
                break
    if not tip:
        return []
    chain = []
    seen = set()
    current = tip
    while current and current != leaf and current not in seen:
        seen.add(current)
        node = nodes.get(current)
        if not node:
            return None
        chain.append(node)
        parent = node.get("parentUuid")
        current = str(parent) if parent else None
    if leaf and current != leaf:
        return None
    chain.reverse()
    return chain


def finished_events(events: list[dict]) -> list[dict]:
    kept = []
    pending = []
    saw_assistant = False
    for event in events:
        if event.get("role") == "user":
            if pending and saw_assistant:
                kept.extend(pending)
            pending = [event]
            saw_assistant = False
            continue
        if not pending:
            continue
        pending.append(event)
        if event.get("role") == "assistant" and str(event.get("text") or "").strip():
            saw_assistant = True
    if pending and saw_assistant:
        kept.extend(pending)
    return kept


def cursor_history_user_texts(cursor_chat: str) -> list[str] | None:
    script = Path(__file__).with_name("append_claude_turns.js")
    result = hidden_run(
        ["node", str(script), "--cursor-chat", cursor_chat, "--print-users"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None
    users = payload.get("users")
    if not isinstance(users, list):
        return None
    return [clean_cursor_user_text(str(text or "")) for text in users if clean_cursor_user_text(str(text or ""))]


def cursor_user_texts(cursor_chat: str) -> list[str]:
    host_users = cursor_history_user_texts(cursor_chat)
    if host_users is not None:
        return host_users
    path = find_cursor_transcript(cursor_chat)
    if not path:
        return []
    return [str(turn.get("user") or "").strip() for turn in cursor_turns_from_transcript(path)]


def grouped_finished_turns(events: list[dict]) -> list[list[dict]]:
    turns = []
    current = []
    for event in events:
        if event.get("role") == "user":
            if current:
                turns.append(current)
            current = [event]
            continue
        if current:
            current.append(event)
    if current:
        turns.append(current)
    return turns


def missing_claude_events(transcript: Path, cursor_chat: str) -> list[dict]:
    rows = read_jsonl(transcript)
    chain = current_chain(rows)
    out_dir = Path(os.environ.get("TEMP", ".")) / f"claude-shared-pull-{cursor_chat}"
    events, _images, _tools = events_from_chain(chain, rows, out_dir / "images", 0, 0)
    remaining = {}
    for text in cursor_user_texts(cursor_chat):
        remaining[text] = remaining.get(text, 0) + 1
    missing = []
    for turn in grouped_finished_turns(finished_events(events)):
        text = str((turn[0] or {}).get("text") or "").strip()
        count = remaining.get(text, 0)
        if count > 0:
            remaining[text] = count - 1
            continue
        missing.extend(turn)
    return missing


def initial_pull_leaf(transcript: Path, cursor_chat: str) -> str | None:
    rows = read_jsonl(transcript)
    chain = current_chain(rows)
    cursor_users = cursor_user_texts(cursor_chat)
    cursor_index = 0
    last_user_uuid = None
    for node in chain:
        text, _images = user_text_and_images(node)
        if node.get("type") != "user" or (node.get("origin") or {}).get("kind") != "human" or not text or is_noise(text) or is_summary(text):
            continue
        wanted = text.strip()
        found = None
        for index in range(cursor_index, len(cursor_users)):
            if cursor_users[index] == wanted:
                found = index
                break
        if found is None:
            break
        cursor_index = found + 1
        last_user_uuid = str(node.get("uuid"))
    if not last_user_uuid:
        return current_leaf(transcript)
    leaf = last_user_uuid
    started = False
    for node in chain:
        uid = str(node.get("uuid") or "")
        if uid == last_user_uuid:
            started = True
            continue
        if not started:
            continue
        text, _images = user_text_and_images(node)
        if node.get("type") == "user" and (node.get("origin") or {}).get("kind") == "human" and text and not is_noise(text) and not is_summary(text):
            break
        if uid:
            leaf = uid
    return leaf


def pull_claude_turns(args) -> dict:
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat for the bound Cursor chat.")
    binding = resolve_binding(args.cursor_chat)
    if not binding:
        return {"shared": False, "pulled": 0}
    session_id = binding.get("sessionId")
    transcript = find_transcript(session_id) or Path(binding["transcript"])
    if not transcript.exists():
        raise SystemExit("No transcript selected.")
    stat = transcript.stat()
    same_file = (
        binding.get("transcript") == str(transcript)
        and binding.get("claudeMtimeNs") == stat.st_mtime_ns
        and binding.get("claudeSize") == stat.st_size
    )
    if same_file and binding.get("lastPulledLeaf"):
        return {
            "shared": True,
            "pulled": 0,
            "unchanged": True,
            "transcript": str(transcript),
        }

    events = missing_claude_events(transcript, args.cursor_chat)
    users = [event.get("text") for event in events if event.get("role") == "user"]
    out_dir = Path(os.environ.get("TEMP", ".")) / f"claude-shared-pull-{args.cursor_chat}"
    payload = {
        "shared": True,
        "sessionId": session_id,
        "cursorChatId": args.cursor_chat,
        "transcript": str(transcript),
        "pulled": 0,
        "wouldPull": users,
        "unchanged": False,
    }
    if args.dry_run or not users:
        if not args.dry_run:
            remember_binding_fields(args.cursor_chat, claude_pull_marker(transcript))
        return payload

    out_dir.mkdir(parents=True, exist_ok=True)
    events_file = out_dir / "events.json"
    events_file.write_text(json.dumps({"events": events}), encoding="utf-8")
    script = Path(__file__).with_name("append_claude_turns.js")
    result = hidden_run(
        [
            "node",
            str(script),
            "--cursor-chat",
            args.cursor_chat,
            "--events",
            str(events_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise SystemExit((result.stderr or result.stdout or "Could not append Claude turns.").strip())
    appended = json.loads(result.stdout or "{}")
    remember_binding_fields(args.cursor_chat, claude_pull_marker(transcript))
    payload["pulled"] = int(appended.get("appended") or 0)
    payload["turns"] = appended.get("userTurns") or users
    return payload


def live_bound_chats() -> list[dict]:
    data = drop_stale_bindings(load_bindings())
    chats = []
    for chat_id, binding in (data.get("chats") or {}).items():
        if not cursor_chat_exists(chat_id):
            continue
        chats.append(
            {
                "cursorChatId": chat_id,
                "cursorTitle": cursor_chat_title(chat_id) or binding.get("title"),
                "title": binding.get("title"),
                "sessionId": binding.get("sessionId"),
            }
        )
    chats.sort(key=lambda item: (item.get("cursorTitle") or item.get("title") or "").lower())
    return chats


def match_bound_chats(name: str) -> list[dict]:
    needle = unmarked_bound_title(name).strip().casefold()
    if not needle:
        return []
    exact = []
    partial = []
    for chat in live_bound_chats():
        titles = {
            unmarked_bound_title(chat.get("cursorTitle")).casefold(),
            unmarked_bound_title(chat.get("title")).casefold(),
        }
        titles.discard("")
        if needle in titles:
            exact.append(chat)
        elif any(needle in title for title in titles):
            partial.append(chat)
    return exact or partial


def pull_one_chat(cursor_chat: str, dry_run: bool, wait_idle: float) -> dict:
    deadline = time.time() + max(0.0, wait_idle)
    while True:
        pull_args = argparse.Namespace(cursor_chat=cursor_chat, dry_run=dry_run)
        try:
            return pull_claude_turns(pull_args)
        except SystemExit as error:
            message = str(error)
            if "BUSY" not in message or time.time() >= deadline:
                raise
            time.sleep(0.5)


def cmd_pull(args) -> int:
    wait_idle = float(getattr(args, "wait_idle", 0) or 0)
    if args.all:
        results = []
        for chat in live_bound_chats():
            try:
                result = pull_one_chat(chat["cursorChatId"], args.dry_run, wait_idle)
            except SystemExit as error:
                result = {
                    "shared": True,
                    "cursorChatId": chat["cursorChatId"],
                    "pulled": 0,
                    "error": str(error),
                }
            result["cursorTitle"] = chat.get("cursorTitle")
            result["title"] = chat.get("title")
            results.append(result)
        print(json.dumps({"chats": results}, indent=2))
        return 0 if all(not item.get("error") for item in results) else 1
    if args.name:
        matches = match_bound_chats(args.name)
        if len(matches) != 1:
            print(
                json.dumps(
                    {
                        "matched": False,
                        "name": args.name,
                        "chats": matches,
                    },
                    indent=2,
                )
            )
            return 1
        args.cursor_chat = matches[0]["cursorChatId"]
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat, --name, or --all.")
    result = pull_one_chat(args.cursor_chat, args.dry_run, wait_idle)
    print(json.dumps(result, indent=2))
    return 0


def parse_auto_pull_enabled(value: str | None) -> bool | None:
    if value is None:
        return None
    text = str(value).strip().casefold()
    if text in {"yes", "on", "true"}:
        return True
    if text in {"no", "off", "false"}:
        return False
    raise SystemExit("Use --enabled yes or --enabled no.")


def auto_pull_status(cursor_chat: str) -> dict:
    binding = resolve_binding(cursor_chat)
    if not binding:
        return {"shared": False, "cursorChatId": cursor_chat, "autoPull": False}
    return {
        "shared": True,
        "cursorChatId": cursor_chat,
        "cursorTitle": cursor_chat_title(cursor_chat) or binding.get("title"),
        "title": binding.get("title"),
        "autoPull": auto_pull_enabled(binding),
    }


def cmd_auto_pull(args) -> int:
    enabled = parse_auto_pull_enabled(getattr(args, "enabled", None))
    if args.all:
        chats = []
        for chat in live_bound_chats():
            if enabled is not None:
                remember_binding_fields(chat["cursorChatId"], {"autoPull": enabled})
            chats.append(auto_pull_status(chat["cursorChatId"]))
        print(json.dumps({"chats": chats}, indent=2))
        return 0
    if args.name:
        matches = match_bound_chats(args.name)
        if len(matches) != 1:
            print(json.dumps({"matched": False, "name": args.name, "chats": matches}, indent=2))
            return 1
        args.cursor_chat = matches[0]["cursorChatId"]
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat, --name, or --all.")
    if not resolve_binding(args.cursor_chat):
        print(json.dumps({"shared": False, "cursorChatId": args.cursor_chat, "autoPull": False}, indent=2))
        return 1
    if enabled is not None:
        remember_binding_fields(args.cursor_chat, {"autoPull": enabled})
    print(json.dumps(auto_pull_status(args.cursor_chat), indent=2))
    return 0


def cmd_sync_after_reply(args) -> int:
    if not args.cursor_chat:
        raise SystemExit("Pass --cursor-chat for the bound Cursor chat.")
    binding = resolve_binding(args.cursor_chat)
    pull_error = None
    if binding and not auto_pull_enabled(binding):
        pull_result = {"shared": True, "pulled": 0, "skipped": True, "autoPull": False}
    else:
        try:
            pull_result = pull_one_chat(args.cursor_chat, False, float(args.wait_idle or 0))
        except SystemExit as error:
            pull_result = {"shared": True, "pulled": 0, "error": str(error)}
            pull_error = str(error)
    catch_args = argparse.Namespace(
        cursor_chat=args.cursor_chat,
        cursor_transcript=args.cursor_transcript,
        dry_run=False,
        await_turn=bool(args.await_turn),
    )
    catch_result = catch_up_chat(catch_args)
    if (
        catch_result.get("shared")
        and catch_result.get("latestLiveUser")
        and not catch_result.get("latestLiveWritten")
        and load_settings().get("mayQuitDesktopToWrite") is True
    ):
        catch_result = catch_up_chat(catch_args)
    print(json.dumps({"pull": pull_result, "catchUp": catch_result}, indent=2))
    if pull_error:
        return 1
    if catch_result.get("conflict"):
        return 2
    if (
        catch_result.get("shared")
        and catch_result.get("latestLiveUser")
        and not catch_result.get("latestLiveWritten")
    ):
        return 3
    return 0


def cmd_quit_desktop(_args) -> int:
    # Close Claude Desktop and its desktop session. Leave Cursor's Claude Code extension process alone.
    result = quit_desktop_app()
    print(json.dumps(result, indent=2))
    return 0 if result.get("canWrite") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Claude shared-chat connector")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list")

    paths = sub.add_parser("paths")
    paths.add_argument("--config")
    paths.add_argument("--desktop")
    paths.add_argument("--cursor")

    status = sub.add_parser("status")
    status.add_argument("--session")

    bind = sub.add_parser("bind")
    bind.add_argument("--session", required=True)
    bind.add_argument("--transcript")
    bind.add_argument("--cwd")
    bind.add_argument("--cursor-chat")
    bind.add_argument("--replace", action="store_true")

    binding = sub.add_parser("binding")
    binding.add_argument("--cursor-chat")

    sub.add_parser("bindings")
    sub.add_parser("mark-titles")

    bound = sub.add_parser("bound")
    bound.add_argument("--session", required=True)

    recent = sub.add_parser("recent")
    recent.add_argument("--session")
    recent.add_argument("--cursor-chat")
    recent.add_argument("--turns", type=int, default=8)

    handoff = sub.add_parser("handoff")
    handoff.add_argument("--session")
    handoff.add_argument("--from-chat")
    handoff.add_argument("--independent", action="store_true")
    handoff.add_argument("--turns", type=int, default=8)

    claim = sub.add_parser("claim")
    claim.add_argument("--cursor-chat", required=True)

    unbind = sub.add_parser("unbind")
    unbind.add_argument("--cursor-chat")

    context = sub.add_parser("context")
    context.add_argument("--session")
    context.add_argument("--transcript")
    context.add_argument("--cursor-chat")

    read = sub.add_parser("read")
    read.add_argument("--session")
    read.add_argument("--transcript")
    read.add_argument("--cursor-chat")
    read.add_argument("--out-dir")
    read.add_argument("--no-ancestors", action="store_true")

    events = sub.add_parser("events")
    events.add_argument("--session")
    events.add_argument("--transcript")
    events.add_argument("--cursor-chat")
    events.add_argument("--out-dir")
    events.add_argument("--no-ancestors", action="store_true")

    append = sub.add_parser("append")
    append.add_argument("--turn-file", required=True)
    append.add_argument("--session")
    append.add_argument("--transcript")
    append.add_argument("--cwd")
    append.add_argument("--cursor-chat")
    append.add_argument("--allow-copy", action="store_true")
    append.add_argument("--queue", action="store_true")
    append.add_argument("--allow-conflict", action="store_true")

    flush = sub.add_parser("flush")
    flush.add_argument("--session")
    flush.add_argument("--transcript")
    flush.add_argument("--cursor-chat")
    flush.add_argument("--allow-copy", action="store_true")
    flush.add_argument("--allow-conflict", action="store_true")

    pending = sub.add_parser("pending")
    pending.add_argument("--session")
    pending.add_argument("--transcript")
    pending.add_argument("--cursor-chat")

    permission = sub.add_parser("permission")
    permission.add_argument("--allow-quit")

    catch_up = sub.add_parser("catch-up")
    catch_up.add_argument("--cursor-chat", required=True)
    catch_up.add_argument("--cursor-transcript")
    catch_up.add_argument("--dry-run", action="store_true")
    catch_up.add_argument("--await-turn", action="store_true")

    pull = sub.add_parser("pull")
    pull.add_argument("--cursor-chat")
    pull.add_argument("--name")
    pull.add_argument("--all", action="store_true")
    pull.add_argument("--dry-run", action="store_true")
    pull.add_argument("--wait-idle", type=float, default=0)

    auto_pull = sub.add_parser("auto-pull")
    auto_pull.add_argument("--cursor-chat")
    auto_pull.add_argument("--name")
    auto_pull.add_argument("--all", action="store_true")
    auto_pull.add_argument("--enabled")

    sync_after_reply = sub.add_parser("sync-after-reply")
    sync_after_reply.add_argument("--cursor-chat", required=True)
    sync_after_reply.add_argument("--cursor-transcript")
    sync_after_reply.add_argument("--wait-idle", type=float, default=60)
    sync_after_reply.add_argument("--await-turn", action="store_true")

    sync = sub.add_parser("sync")
    sync.add_argument("--session")
    sync.add_argument("--transcript")
    sync.add_argument("--cursor-chat")
    sync.add_argument("--allow-copy", action="store_true")

    sync_cwd = sub.add_parser("sync-cwd")
    sync_cwd.add_argument("--session")
    sync_cwd.add_argument("--cwd")
    sync_cwd.add_argument("--cursor-chat")
    sync_cwd.add_argument("--allow-copy", action="store_true")

    sub.add_parser("quit-desktop")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not (args.command == "paths" and (args.config or args.desktop or args.cursor)):
        resolve_claude_paths()
        resolve_cursor_paths()
    commands = {
        "paths": cmd_paths,
        "list": cmd_list,
        "status": cmd_status,
        "bind": cmd_bind,
        "binding": cmd_binding,
        "bindings": cmd_bindings,
        "mark-titles": cmd_mark_titles,
        "bound": cmd_bound,
        "recent": cmd_recent,
        "handoff": cmd_handoff,
        "claim": cmd_claim,
        "unbind": cmd_unbind,
        "context": cmd_context,
        "read": cmd_read,
        "events": cmd_events,
        "append": cmd_append,
        "flush": cmd_flush,
        "pending": cmd_pending,
        "permission": cmd_permission,
        "catch-up": cmd_catch_up,
        "pull": cmd_pull,
        "auto-pull": cmd_auto_pull,
        "sync-after-reply": cmd_sync_after_reply,
        "sync": cmd_sync,
        "sync-cwd": cmd_sync_cwd,
        "quit-desktop": cmd_quit_desktop,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
