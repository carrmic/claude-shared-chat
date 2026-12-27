---
name: claude-shared-chat
description: Continues a chosen Claude Code or Claude Desktop Code session in a Cursor chat by reading and updating Claude's own session files. Use when the user says import a Claude chat, connect to a Claude chat, continue a Claude chat in Cursor, bring a Claude chat into Cursor, open my Claude chat here, list my Claude chats, show my Claude Code sessions, which Claude chats can I import, synchronize with a Claude chat, sync this chat with Claude, sync all my bound Claude chats, pull in what Claude added, bring the new Claude messages into Cursor, is this chat bound to Claude, is this a shared Claude chat, unbind this chat from Claude, disconnect this chat from Claude, which Cursor chats are bound to Claude, is automatic pull on, turn off automatic pull from Claude, turn automatic pull back on, find my Claude chat folders, or the Claude chats are in this folder. Also use when a Claude import is waiting for a new chat, or when the current chat is already bound to a Claude session.
---

# Claude shared chat

Version 1.0.0

Use this when the user wants a Cursor chat to continue a Claude Code session on Claude's own files.

Read [reference.md](reference.md) for paths and command details.

The helper is:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py"
```

## What the user can say

Treat these as the same request:

- Import a Claude chat, connect to a Claude chat, continue a Claude chat in Cursor, bring a Claude chat into Cursor, or open my Claude chat here: start a shared chat, unless this chat is already bound. If this chat is already bound, continue that shared chat.
- List my Claude chats, show my Claude Code sessions, or which Claude chats can I import: run `list`. If they only asked to see the chats, show the titles and last updated times. If they asked which chats they can import, use the clickable import question.
- Synchronize with a Claude chat, sync this chat with Claude, sync all my bound Claude chats, pull in what Claude added, or bring the new Claude messages into Cursor: pull the missing Claude turns.
- Is this chat bound to Claude, or is this a shared Claude chat: check `binding --cursor-chat` with this chat id and say whether it is bound.
- Unbind this chat from Claude, or disconnect this chat from Claude: unbind that chat.
- Which Cursor chats are bound to Claude: run `bindings` and show the bound chats.
- Is automatic pull on, turn off automatic pull from Claude, or turn automatic pull back on: check or change automatic pull.
- Find my Claude chat folders: run `paths`. If a folder is missing or more than one matched, ask where it is.
- The Claude chats are in this folder: save that folder with `paths --config`, then continue the request that needed it.

## Know whether this chat is shared

1. Run `binding --cursor-chat` with this chat's id. Do not run `binding` without the chat id. A missing chat id is not a shared chat.
2. If a binding exists for this chat id, this is a Claude-shared chat. Read Claude's transcript, use the bound working directory, and append each finished Cursor turn to that same transcript.
3. If this chat is the continuation of a bound imported chat after a workspace move, and `binding` for the new chat id reports `shared: false`, run `bind --replace` with this chat's current id. Do not take over another chat's binding except for that same continued chat. An independent import stays unbound after a workspace move.
4. If there is no binding, check for a pending import with `handoff` only when this chat was opened to finish a failed automatic create. Claim it with `claim --cursor-chat` and this chat's id, then fill this chat only if its history is still empty. If that pending import is independent, claim leaves the chat unbound.
5. If there is no binding and no pending import, treat the chat as an ordinary Cursor chat unless the user asks to import, connect, continue, bring in, or open a Claude chat here. Another Cursor chat being bound does not make this chat shared. An independent import is an ordinary Cursor chat after the fill.

## Start a shared chat

The chat where the user asks to import, connect, continue, bring in, or open a Claude chat stays the request chat. Do not bind that chat, rename it, or continue the Claude work there. Do not write the request chat's setup into Claude.

Ask these questions in the request chat, before creating the new chat. Do not move the user into the new chat to ask them.

1. Run `list`. Do not import every session. The first run finds this computer's Claude chat folders and Cursor chat folders and saves them. Later runs use those saved folders. If `list` says the Claude chat folders were not found, or that more than one folder matched, ask where the Claude chats are stored and save that folder with `paths --config`. If it asks about the Claude Desktop chat-list folder, save that folder with `paths --desktop`. If it says the Cursor chat folders were not found, or that more than one folder matched, ask where the Cursor chats are stored and save that folder with `paths --cursor`. The list shows each chat Claude Desktop currently lists, once. Earlier files that Claude left behind when it continued the same chat stay on disk and are still read when that chat is transferred. Do not skip those earlier files. Chats that Claude Desktop no longer lists stay on disk and stay off the picker.
2. Ask which chat to import with a clickable question. Do not also print the full list in the chat. Each choice shows the title and last updated time. Add size, live or closed, project, or session id only when two choices would otherwise look the same. If the same Claude session appears more than once, offer it once. If the user named a title and more than one chat fits, or two choices would look the same, say briefly what differs before the question. Do not explain every chat when the choices are already distinct. Wait for the user to pick one session, unless they already named one chat and only one chat matches.
3. Ask how the chat should come into Cursor with a clickable question. The prompt is: How should this chat come into Cursor? The choices are Bound: Continue the same Claude chat. Later turns write back to Claude. Independent: Copy the chat into Cursor only. Later turns stay in Cursor, and Claude is left unchanged.
4. If the user chose Bound, run `bound --session` for the chosen Claude session. If `bound` is true, warn that this Claude chat is already imported and bound to the existing Cursor chat. Name that Cursor chat's title and id. Do not create another Cursor chat, and do not bind the same Claude chat twice. A binding whose Cursor chat was deleted does not count. An independent copy is still allowed when that Claude chat is already bound.
5. If the user chose Bound, ask whether Cursor may close Claude Desktop when it needs to write. Ask this on every new bound import, even if an earlier answer is saved. Save the new answer with `permission --allow-quit yes` or `permission --allow-quit no`. Skip this question for an independent import.
6. Run `status` for a bound import. If Claude Desktop is open, that is expected. Reading is allowed while Claude is open. Creating and filling the Cursor chat does not write Claude's files. Do not ask the user to quit Claude just to create the chat.
7. Create the new Cursor chat and fill it with the Claude history before the user opens it:

```powershell
node "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\create_filled_chat.js" --session "<session-id>"
```

The script creates the chat, writes the Claude turns into that chat, titles it with the Claude session title, and prints the new Cursor chat id. Binding then adds `[C] ` at the start of that Cursor title. The filled history is the conversation Claude shows: earlier session files, user messages, assistant replies, compact tool cards, and screenshots. Keep tool results inside the expandable cards. Do not paste them into the assistant reply. Do not send a live message into the new chat to fill it. A live message would make Cursor answer again. An independent import uses this same fill.
8. If the user chose Bound, bind the new chat, not the request chat:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" bind --session "<session-id>" --cursor-chat "<new-cursor-chat-id>"
```

If the user chose Independent, do not bind the new chat. A bound chat gets `[C] ` at the start of its Cursor title. An independent chat keeps the plain Claude title.
9. Tell the user the new chat is ready, using the Cursor title, Claude title, and session id, whether it is bound or independent, and that they can open it. Do not ask them to open a blank chat and say continue. Do not move them into that chat.
10. If create-and-fill fails, run `handoff` for the chosen session, pass the request chat id with `--from-chat` when known, and pass `--independent` when the user chose Independent. Tell the user the automatic create failed.
11. If `bind` reports `alreadyBound`, stop. Do not leave a second Cursor chat bound to that Claude session.

## Unbind a shared chat

Use this when the user asks to unbind or disconnect a Cursor chat from Claude.

1. Run `bindings`. Each live bound chat is listed with its Cursor title, Claude title, session id, and Cursor chat id.
2. If the user named one bound chat and only one matches, use that chat. If more than one bound chat could match, or the request is vague, say briefly what differs when the choices would otherwise look the same, then ask which chat to unbind with a clickable question. Each choice shows the Cursor title.
3. Ask with a clickable question whether to unbind that chat. The choices are Unbind and Keep bound.
4. If the user chose Unbind, run `unbind --cursor-chat` with that Cursor chat id. Unbind writes any finished turns from while the chat was bound that are not yet in Claude, then removes the binding and takes `[C] ` off the start of the Cursor title. If turns are still waiting, or Claude's transcript moved on, unbind stops and leaves the chat bound.
5. After unbind, the Cursor chat keeps its history and stays in the same project folder. Later turns stay in Cursor. Claude's session files stay where they are. That Claude chat can be bound again later.

Do not unbind the request chat unless it is itself bound. Do not delete the Cursor chat or Claude's session files when unbinding.

## When the filled chat is opened

The filled chat already contains the Claude history. Do not create another chat and do not fill it again.

1. Run `binding --cursor-chat` with this chat id. If this chat is bound, continue with the shared-chat steps below. If this chat is an independent import, treat it as an ordinary Cursor chat. Use the filled history already in this chat. Do not bind it, do not read or write Claude's session files, and do not write later turns back to Claude.
2. If the workspace later moves and a bound Cursor chat id changes, bind again with the new chat id and `--replace`.
3. For a bound chat, run `read --session` for the bound session and use that Claude transcript, including tool results. Run `context` and read the listed memory files. Prefer the memory files that belong to this session's work.
4. Continue that work in this chat. Use the bound working directory when the chat is bound.
5. Later Cursor turns in a bound chat write back to Claude under the write rules below. The imported Claude history is already in Claude's transcript. Do not append those imported turns again.

## While the shared chat is active

On every turn, including turns that only read:

1. Run `binding --cursor-chat` with this chat id. If this chat is the continuation of the imported chat after a workspace move and the new chat id is unbound, bind again with the current chat id before writing.
2. Run `sync --cursor-chat` with this chat id. If turns are waiting and Claude Desktop is fully quit, `sync` writes them. If turns are waiting and closing is already allowed, `sync` closes Claude Desktop and writes them.
3. If `sync` reports a pending conflict, ask before writing those queued turns. Claude's transcript moved on while the turns were waiting.
4. If queued turns are waiting and the close permission is still unset, ask once whether Cursor may close Claude Desktop when it needs to write. Save the answer with `permission --allow-quit yes` or `permission --allow-quit no`.

After every finished Cursor turn in a bound chat, write that turn back to Claude. Include the user's text, the reply, and any questions about the skill. A finished turn still writes when Cursor's reply is empty. Write the empty reply as it is. Do not invent a reply. Do not mark a turn as excluded from Claude. The request chat stays unbound, so its import questions never write to Claude. An independent import does not write turns back to Claude.

Write-back does not depend on this chat remembering to append. After the bound chat finishes a turn, the user hook waits until that chat is idle. If automatic pull is on for that chat, it pulls any finished Claude turns the chat does not already have. Then `catch-up --cursor-chat` writes any finished Cursor turn that is not yet in Claude, including a finished turn whose reply is empty. Write-back stays on when automatic pull is off. The Cursor transcript can appear or update after the reply, so catch-up waits for that finished turn, including a later turn that is not in the transcript yet. If the latest turn has no reply text yet and the chat is still answering, catch-up leaves that turn for the next write. If this chat also appends, a turn already in Claude is skipped.

1. If this chat appends itself, write a turn file with the user text, the Cursor reply, any screenshots, and the tool calls plus their results. Leave out a tool only when its command runs the shared-chat helper and does no other work.
2. Run `append --cursor-chat` with this chat id, or let catch-up write the finished turn. Do not append from the request chat, and do not append without the chat id.
3. If Claude Desktop is still open and the user already allowed Cursor to close it, the write quits Desktop, waits until Desktop and its session are fully gone, and then writes. If the first quit leaves Claude still running, it tries again before queueing.
4. If Claude Desktop is still open and closing is not allowed, the turn is queued. Do not append that same turn again later. The next `sync` or `catch-up` writes it after Desktop is quit, or closes Desktop and writes it if closing is already allowed. A queued turn stays queued until that write succeeds.
5. Write the Cursor reply text as the reply. Do not add `injected from Cursor`.
6. Do not write a shared-chat helper command to Claude. That includes the binding check, queue flush, sync, pull, and catch-up. Keep the user's text, the reply, and every other tool.
7. Keep the bound working directory on the written turns and on Claude Desktop's session record.
8. Write to the transcript in the Claude project folder for the working directory Claude Desktop has open. If that session also exists in another project folder, use the open copy. Copy any later turns from the other copy onto the open file before writing a new turn.

Do not wait for a final handoff. Write each finished turn as the shared chat continues. If a turn was queued, the next `sync` after Desktop is quit writes it and then deletes the waiting entry.

## Bring new Claude turns into Cursor

Use this when the user asks to synchronize with a Claude chat, sync this chat with Claude, sync all bound Claude chats, pull in what Claude added, or bring the new Claude messages into Cursor. Automatic pull is on by default for every bound chat. After every bound reply, a user hook pulls missing Claude turns once that chat is idle, unless automatic pull is off for that chat, and then writes the finished Cursor turn back to Claude. Asking to sync still pulls, even when automatic pull is off.

1. If the user asked to sync every bound chat, run `pull --all`.
2. If the user named one chat, run `pull --name` with that name. The name can be the Cursor title or the Claude title, with or without `[C] `.
3. If `pull --name` finds more than one chat, or none, say what matched and ask which chat with a clickable question.
4. If this chat is the bound chat being synced and it is still answering, do not wait here. If automatic pull is on, the after-reply pull will sync it when this reply finishes. If automatic pull is off, say that this chat can be synced after the reply finishes.
5. Tell the user which Claude turns were added. Those turns are added at the end of the bound chat.

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" pull --all
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" pull --name "<chat name>"
```

## Turn automatic pull off or on

Write-back to Claude stays on for every bound chat. Automatic pull from Claude into Cursor is on by default. Do not ask about automatic pull when creating a new bound chat.

Use this when the user asks whether automatic pull is on, asks to turn automatic pull off or on, or asks to turn automatic pull back on.

1. If this chat is bound and the user did not name another chat, use this chat.
2. If the user named one bound chat, run `auto-pull --name` with that name.
3. If the user asked for every bound chat, run `auto-pull --all`.
4. If more than one bound chat could match, or the request is vague, ask which chat with a clickable question.
5. To turn it off, add `--enabled no`. To turn it on, add `--enabled yes`. To check it, run `auto-pull` without `--enabled`.
6. Tell the user whether automatic pull is on or off. Asking to sync still brings Claude turns into Cursor.

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --cursor-chat "<cursor-chat-id>"
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --name "<chat name>" --enabled no
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --all --enabled yes
```

## Claude Desktop check

Closing the Claude window is not enough. Claude Desktop must be fully quit before any transcript or Desktop session-record write.

If Claude is open and the user only wants to look at the chat, do not warn them to quit. Warn only when Cursor is about to write.

On every new bound import, ask whether Cursor may close Claude Desktop when it needs to write. Skip that question for an independent import. After a yes, close it, wait until it is fully quit, and write. After a no, leave it open and queue the turns. While that shared chat stays open, use the answer saved for that import.

Claude Desktop does not need to stay closed forever. Keep it quit while this Cursor chat is actively writing turns back. After that work is done, the user can reopen Claude Desktop and continue the same session.

## Do not

- Import sessions the user did not choose
- Bind an independent import
- Put `[C] ` on an independent chat or on Claude's own title
- Create a second Cursor chat bound to a Claude session that is already bound to an existing Cursor chat
- Unbind a chat while finished bound turns are still waiting to write
- Write while Claude Desktop is still open
- Attach new turns to an old side branch
- Pretend Cursor replies were written by Claude or Opus
- Quit Claude Desktop unless the user agreed, or unless they already asked Cursor to close it for the handoff
- Leave written turns in the pending file
