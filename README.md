# Claude Shared Chat for Cursor/Grok Build

Version 1.1.0

This Grok Build plugin continues a chosen Claude Code or Claude Desktop Code session in a Cursor chat. A bound chat reads and updates Claude's own session files, so later turns can stay on the same Claude transcript.

The plugin includes the skill, the helper scripts, and the write-back hook. Installing the plugin turns all of that on together. It does not need to be listed in the marketplace.

The request chat that starts an import stays separate and unbound. The new Cursor chat is filled with the Claude history before it is opened.

## Requirements

- Windows
- [Cursor / Grok Build](https://cursor.com/download)
- [Claude Desktop](https://claude.com/download), which includes Claude Code, or [Claude Code](https://code.claude.com/docs/en/setup)
- [Python 3](https://www.python.org/downloads/)
- [Node.js](https://nodejs.org/en/download)

Check Python and Node.js:

```powershell
python --version
node --version
```

Python 3 and Node.js are required because the helper scripts and the write-back hook use them. If `python --version` does not print a Python 3 version, install Python 3 and open a new terminal.

Regular Claude chats from claude.ai are not included. Those chats live on Anthropic's servers.

## Install

1. Copy or clone this repository to:

```text
%USERPROFILE%\.cursor\plugins\local\claude-shared-chat
```

2. Reload Cursor, or run Developer: Reload Window.
3. Open Customize and confirm that the `claude-shared-chat` plugin, its skill, and its stop hook are loaded.

The hook writes each finished bound Cursor turn back to Claude. Do not also install the same skill and hook separately, or write-back can run twice.

## First run

On the first run, the helper finds this computer's Claude folders and Cursor chat folders and saves them for that install. Later runs reuse the saved folders. If a saved folder is missing, it searches again. If it cannot find one clear match, it asks where the folders are.

Saved paths stay in that install's settings. They are not stored in the plugin files.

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

The helper scripts are in `skills/claude-shared-chat/scripts`, next to `SKILL.md`.

See [skills/claude-shared-chat/SKILL.md](skills/claude-shared-chat/SKILL.md) and [skills/claude-shared-chat/reference.md](skills/claude-shared-chat/reference.md) for the full command list and write rules.
