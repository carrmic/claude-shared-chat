# Claude shared-chat reference

## Paths

On the first run, the helper finds this computer's Claude folders and Cursor chat folders and saves them in `settings.json` under `claudePaths` and `cursorPaths`. Later runs use those saved folders. If a saved Claude projects folder or Cursor sessions folder is missing, it searches again.

Usual places:

- Claude config: `CLAUDE_CONFIG_DIR` when that folder contains `projects`, otherwise `~/.claude`
- Transcripts: `<claude-config>\projects\<project>\<session-id>.jsonl`
- Session titles: `<claude-config>\projects\<project>\<session-id>\custom-title.json`
- Live sessions: `<claude-config>\sessions\*.json`
- Desktop session list: a `claude-code-sessions` folder under the user's Claude Desktop app-data folder
- Cursor chat host: `GROK_HOME\agent-host-daemon` when that folder contains `sessions` or `projects`, otherwise `~/.grok\agent-host-daemon`
- Cursor chat sessions: `<cursor-host>\sessions`
- Cursor transcripts: `<cursor-host>\projects\<project>\agent-transcripts\<chat-id>\<chat-id>.jsonl`
- Bindings: `~/.cursor/claude-shared-chats/bindings.json`
- Close permission and saved paths: `~/.cursor/claude-shared-chats/settings.json`
- Pending write-backs: `~/.cursor/claude-shared-chats/pending/<session-id>.json`
- Pending import for a new chat: `~/.cursor/claude-shared-chats/handoff.json`
- Project memory: `<claude-config>\projects\<project>\memory\`
- File history: `<claude-config>\file-history\<session-id>\`

If the usual Claude places are empty, the helper searches only Claude-named folders under the user's home and app-data folders. If the usual Cursor places are empty, it searches only Grok-named folders under the user's home folder. If none match, or more than one matches, it stops and asks. Save a chosen folder with `paths --config`, `paths --desktop`, or `paths --cursor`.

A desktop `local_*.json` file points at a transcript through `cliSessionId`.

## Commands

Run these with Python.

List sessions:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" list
```

Show or save the Claude and Cursor folders for this install:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" paths
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" paths --config "<claude-config-or-projects-folder>"
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" paths --desktop "<claude-code-sessions-folder>"
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" paths --cursor "<cursor-chat-folder>"
```

`list` shows the chats Claude Desktop currently lists, using each chat's current file. If the same session id exists in more than one Claude project folder, the current file is the copy in the project folder for the working directory Claude Desktop has open. Write-back uses that same file. If another copy has later turns, those turns are copied onto the open file before a new turn is written. Desktop's working directory is not changed to a project folder that does not already contain that session file. The import question offers those chats by title and last updated time. Do not also print the full list in the request chat. If the same session appears twice, offer it once. If more than one chat fits the request, or two choices would look the same, say briefly what differs before asking. When a long chat is compacted or forked, Claude starts a new session file and leaves the old file on disk with the same title. Those earlier files are hidden from the list so the same chat is not offered more than once. They stay on disk, and `read` still opens them so the transferred chat includes the earlier conversation. Transcript files with no current Desktop session, or with an archived Desktop session, stay on disk and stay off the list. `bind` and `read` still work if a session id is given directly.

Check whether writing is safe:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" status --session "<session-id>"
```

Show the recent Claude turns that the new chat should display:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" recent --session "<session-id>"
```

Check whether an import is waiting for a new chat:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" handoff
```

Export the Claude turns that the new Cursor chat should be filled with:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" events --session "<session-id>"
```

Create a new Cursor chat and fill it with that Claude history before the user opens it:

```powershell
node "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\create_filled_chat.js" --session "<session-id>"
```

The script prints the new Cursor chat id and title. The filled chat shows the same conversation Claude shows: user messages, assistant replies, compact tool cards, and screenshots. Tool results stay inside the expandable cards. They are not pasted into the assistant reply. When Claude saved a long result to a tool-results file, the card uses that saved file. Cursor writes its own summary for a finished tool group. A Claude tool-load step is stored as its own tool card, so Cursor counts the web searches separately from that load. After the user picks the Claude chat, ask whether the new chat is bound or independent. Bind a bound import. Do not bind an independent import. Do not bind the request chat. Do not send a live message into the new chat just to make the history appear.

Prepare an import for a new chat only if automatic create-and-fill fails. This does not bind the request chat:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" handoff --session "<session-id>" --from-chat "<request-chat-id>"
```

Pass `--independent` when the user chose an independent copy.

Claim that pending import in the new chat:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" claim --cursor-chat "<new-cursor-chat-id>"
```

Check whether a Claude session is already bound to a Cursor chat that still exists:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" bound --session "<session-id>"
```

List the Cursor chats that are currently bound:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" bindings
```

Bind this Cursor chat to a Claude session:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" bind --session "<session-id>" --cursor-chat "<cursor-chat-id>"
```

`binding --cursor-chat` matches only that chat id. Pass the current chat id every time. Without a chat id, `binding` reports `needsChatId` and does not treat the chat as shared. An unbound chat reports `shared: false`, even when another Cursor chat is already bound. `bound --session` reports a live binding only when that Cursor chat still exists. `bind` refuses a second live binding for the same Claude session. Bind again with the new chat id when the same bound imported chat continues after a workspace move. Use `--replace` only for that continuation. An independent import stays unbound.

After a bound import, `bind` puts `[C] ` at the start of the Cursor chat title. An independent import uses the same fill and the plain Claude title, and stays unbound. The request chat that started the import stays unbound. The `[C] ` mark stays on the Cursor title. Claude's own title is unchanged.

Read the shared chat, including earlier session files, summaries, tool cards, and screenshots:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" read --session "<session-id>"
```

Clear the binding when this Cursor chat should stop sharing a Claude session:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" unbind --cursor-chat "<cursor-chat-id>"
```

Ask which bound chat to unbind with a clickable question when more than one could match. `unbind` first writes any finished turns from while the chat was bound that are not yet in Claude. If those turns are still waiting, or Claude's transcript moved on, `unbind` leaves the chat bound. After a successful unbind, the binding is removed and `[C] ` is taken off the start of the Cursor title. If the user renamed the chat, only that leading mark is removed. The Cursor chat keeps its history and project folder. Later turns stay in Cursor. Claude's session files stay where they are.

Put `[C] ` on every currently bound Cursor chat:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" mark-titles
```

Show memory, file history, working directory, and earlier session files:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" context --session "<session-id>"
```

Check status, flush queued turns if Desktop is quit, and report conflicts:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" sync --session "<session-id>"
```

Save the close permission for the current import:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" permission --allow-quit yes
```

Write any finished bound-chat turns that are not yet in Claude:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" catch-up --cursor-chat "<cursor-chat-id>"
```

Pull finished Claude turns that the bound Cursor chat does not already have:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" pull --all
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" pull --name "<chat name>"
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" pull --cursor-chat "<cursor-chat-id>"
```

`pull` compares Claude's file time and size with the last check. If both are the same, it stops. If the file changed, it appends finished Claude turns that the bound chat does not already have. It matches those turns against the bound chat's current history, including turns already pulled in. `--all` syncs every live bound chat. `--name` matches the Cursor title or the Claude title. Use `--dry-run` to see the turns it would append. Use `--wait-idle` to keep trying while that chat is still answering. Cursor turns already in the bound chat are not appended again. Pulled turns are added at the end of the bound chat.

`catch-up` reads the bound Cursor chat, skips imported history, and writes each later finished turn that Claude does not already have, including a finished turn whose reply is empty. The empty reply is written as it is. The Cursor transcript can appear or update after the reply, so catch-up waits for that finished turn before deciding nothing new needs to be written. If the latest turn has no reply text yet and the chat is still answering, catch-up leaves that turn unwritten. A user `stop` hook runs `sync-after-reply` after the bound chat replies. That waits until the chat is idle, pulls missing Claude turns when automatic pull is on, and then writes the finished Cursor turn back to Claude. Write-back stays on when automatic pull is off. The request chat is unbound, so catch-up and pull write nothing for it. Use `--dry-run` to see the turns catch-up would write.

Automatic pull is on by default. A binding with no `autoPull` value is treated as on. `auto-pull` checks or changes that setting for one bound chat or every bound chat. `--enabled no` turns the after-reply pull off. `--enabled yes` turns it back on. `pull` still works when automatic pull is off.

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --cursor-chat "<cursor-chat-id>"
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --name "<chat name>" --enabled no
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" auto-pull --all --enabled yes
```

Append one finished Cursor turn:

```powershell
python "$env:USERPROFILE\.cursor\skills\claude-shared-chat\scripts\claude_shared.py" append --cursor-chat "<cursor-chat-id>" --turn-file "$env:TEMP\claude-shared-turn.json"
```

`append`, `sync`, `flush`, and `pending` write or flush only for the bound Cursor chat id. The request chat cannot write Claude's transcript. If Desktop is open and closing is not allowed, `append` queues the turn instead of failing.

Turn file shape:

```json
{
  "user": "Show me the current remote.",
  "userImages": [],
  "assistant": "Here is the current remote.",
  "writeBack": true,
  "tools": [
    {
      "name": "Read",
      "input": { "path": "C:\\Projects\\Example\\docs\\image.png" },
      "result": "Read the design image.",
      "resultImages": ["C:\\Projects\\Example\\docs\\image.png"]
    }
  ]
}
```

## Write rules

- Claude Desktop must be fully quit before a transcript or Desktop session-record write.
- After the user picks the Claude chat, ask whether the new chat is bound or independent. Bound continues the same Claude chat and writes later turns back. Independent copies the chat into Cursor only.
- On every new bound import, ask whether Cursor may close Claude Desktop when it needs to write. Skip that question for an independent import. Store that answer in `settings.json` and use it while that shared chat stays open.
- If Desktop is open and closing is allowed, quit Desktop, wait until the Desktop app and its session process are gone, and then write. Retry that quit before queueing the turn.
- If Desktop is open and closing is not allowed, queue the turn in the pending file.
- On every later turn, run `sync --cursor-chat` with the bound chat id. If Desktop is quit, write queued turns in order, skip any turn already present at the transcript tip, then delete written entries. If turns are waiting and closing is already allowed, `sync` closes Claude Desktop and writes them. Delete the pending file when it is empty. After a bound reply, catch-up retries a queued turn when closing is already allowed.
- If Claude's transcript moved on while turns were waiting, `sync` and `flush` stop and ask before writing.
- `append` walks to the newest descendant of `last-prompt`, writes Claude-style user, tool, tool-result, and assistant records, then updates `last-prompt`.
- Cursor tool names are mapped onto Claude names where they match: `StrReplace` to `Edit`, `Shell` to `PowerShell`.
- A tool is left out of the Claude write only when its command runs the shared-chat helper and does no other work. The user's text, the reply, and every other tool still write.
- Screenshots are stored in the transcript as PNG image records.
- The bound working directory is written on the new turns and on the Desktop session record.
- If the transcript cwd drifted back to a parent folder, `read` and `bind` recover the project folder from Desktop `writtenRepositories` when recent tool paths are in that folder.
- Assistant replies are written as the Cursor reply text, without an `injected from Cursor` label, and marked as model `cursor-grok-4.7`.
- A bound chat writes every finished turn back to Claude, including questions about the skill. The request chat stays unbound, so its import questions never write to Claude.
- After a bound chat finishes a turn, catch-up writes that turn even if the chat itself did not append.
- A finished Cursor turn still writes when the reply is empty. Do not invent a reply for that turn.
- Shared-chat helper commands stay in Cursor. They are not written to Claude.
- A bound Cursor chat title starts with `[C] `. Unbind removes that mark and stops later write-back.

## What the tests showed

- F5 can make appended lines visible while a session is open.
- An open session keeps its old in-memory history and ignores those lines on the next reply.
- A full Claude Desktop quit, then a write onto the current tip, lets Claude resume from the new turns.
