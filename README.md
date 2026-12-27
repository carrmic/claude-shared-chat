# Claude shared chat

Version 1.0.0

This Cursor skill continues a chosen Claude Code or Claude Desktop Code session in a Cursor chat. A bound chat reads and updates Claude's own session files, so later turns can stay on the same Claude transcript.

The request chat that starts an import stays separate and unbound. The new Cursor chat is filled with the Claude history before it is opened.

## Requirements

- Windows
- Cursor / Grok Build
- Claude Code or Claude Desktop Code
- Python 3
- Node.js

Regular Claude chats from claude.ai are not included. Those chats live on Anthropic's servers.

## Install

1. Copy this repository to:

```text
%USERPROFILE%\.cursor\skills\claude-shared-chat
```

2. Copy `hooks\claude-shared-writeback.py` to:

```text
%USERPROFILE%\.cursor\hooks\claude-shared-writeback.py
```

3. Add the `stop` hook from `hooks.json` to `%USERPROFILE%\.cursor\hooks.json`. If that file already has other hooks, keep them and add this `stop` entry.

The hook writes each finished bound Cursor turn back to Claude. Sharing only the skill folder does not install the hook.

## First run

On the first run, the helper finds this computer's Claude folders and Cursor chat folders and saves them for that install. Later runs reuse the saved folders. If a saved folder is missing, it searches again. If it cannot find one clear match, it asks where the folders are.

Saved paths stay in that install's settings. They are not stored in the skill files.

## Use

In Cursor, any of these starts the skill:

- Import a Claude chat
- Connect to a Claude chat
- Continue a Claude chat in Cursor
- Bring a Claude chat into Cursor
- Open my Claude chat here
- List my Claude chats
- Show my Claude Code sessions
- Which Claude chats can I import?
- Synchronize with a Claude chat
- Sync this chat with Claude
- Sync all my bound Claude chats
- Pull in what Claude added
- Bring the new Claude messages into Cursor
- Is this chat bound to Claude?
- Is this a shared Claude chat?
- Unbind this chat from Claude
- Disconnect this chat from Claude
- Which Cursor chats are bound to Claude?
- Is automatic pull on?
- Turn off automatic pull from Claude
- Turn automatic pull back on
- Find my Claude chat folders
- The Claude chats are in this folder

An import, connect, continue, bring-in, or open request lists the Claude chats, asks which one to import, and asks whether the new chat should be bound or independent.

- Bound: continue the same Claude chat. Later turns write back to Claude.
- Independent: copy the chat into Cursor only. Claude is left unchanged.

A bound Cursor chat title starts with `[C] `.

## Commands

The helper is:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py"
```

See [SKILL.md](SKILL.md) and [reference.md](reference.md) for the full command list and write rules.
