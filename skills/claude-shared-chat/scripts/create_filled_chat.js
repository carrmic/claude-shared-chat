#!/usr/bin/env node
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const http2 = require("node:http2");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const helper = path.join(__dirname, "claude_shared.py");

function argValue(name) {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) return null;
  return process.argv[index + 1];
}

function findPipe() {
  const names = fs.readdirSync("\\\\.\\pipe\\");
  const pipes = names
    .filter((name) => name.startsWith("grok-build-desktop-") && !name.endsWith("-grep"))
    .sort();
  if (pipes.length === 0) {
    throw new Error("Cursor agent host pipe was not found. Is Cursor open?");
  }
  return "\\\\.\\pipe\\" + pipes[pipes.length - 1];
}

function cursorSessionsRoot() {
  const settingsFile = path.join(os.homedir(), ".cursor", "claude-shared-chats", "settings.json");
  try {
    const settings = JSON.parse(fs.readFileSync(settingsFile, "utf8"));
    const saved = settings && settings.cursorPaths && settings.cursorPaths.sessionsRoot;
    if (saved && fs.existsSync(saved)) return saved;
  } catch (error) {
    // Fall through to the helper.
  }
  const result = spawnSync("python", [helper, "paths"], {
    encoding: "utf8",
    windowsHide: true,
  });
  if (result.status === 0) {
    try {
      const payload = JSON.parse(result.stdout || "{}");
      const sessions = payload.cursorPaths && payload.cursorPaths.sessionsRoot;
      if (sessions && fs.existsSync(sessions)) return sessions;
    } catch (error) {
      // Fall through to the usual folder.
    }
  }
  const grokHome = process.env.GROK_HOME || path.join(os.homedir(), ".grok");
  return path.join(grokHome, "agent-host-daemon", "sessions");
}

function findClientInstanceId() {
  const sessionsRoot = cursorSessionsRoot();
  if (!fs.existsSync(sessionsRoot)) {
    throw new Error("No Cursor host sessions were found.");
  }
  const sessions = fs
    .readdirSync(sessionsRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => path.join(sessionsRoot, entry.name, "session.sqlite"))
    .filter((file) => fs.existsSync(file))
    .sort((left, right) => fs.statSync(right).mtimeMs - fs.statSync(left).mtimeMs);
  for (const db of sessions.slice(0, 12)) {
    const result = spawnSync(
      "python",
      [
        "-c",
        "import sqlite3,sys; con=sqlite3.connect(sys.argv[1]); row=con.execute(\"SELECT value FROM ItemTable WHERE key='agentHost:owningClientInstanceId'\").fetchone(); print(row[0] if row else '')",
        db,
      ],
      { encoding: "utf8", windowsHide: true }
    );
    const value = (result.stdout || "").trim().replace(/^"|"$/g, "");
    if (value) return value;
  }
  throw new Error("Could not find the current Cursor client instance id.");
}

function call(pipe, clientInstanceId, method, body) {
  return new Promise((resolve, reject) => {
    const client = http2.connect("http://localhost", {
      createConnection: () => net.connect(pipe),
    });
    client.on("error", reject);
    const req = client.request({
      ":method": "POST",
      ":path": `/agent.v1.AgentHostService/${method}`,
      "content-type": "application/json",
      "connect-protocol-version": "1",
      "x-agent-host-caller-client-instance-id": clientInstanceId,
    });
    let data = "";
    req.setEncoding("utf8");
    req.on("response", (headers) => {
      req.status = headers[":status"];
    });
    req.on("data", (chunk) => {
      data += chunk;
    });
    req.on("end", () => {
      client.close();
      resolve({ status: req.status, body: data });
    });
    req.on("error", (error) => {
      client.close();
      reject(error);
    });
    req.end(JSON.stringify(body));
  });
}

function encodeVarint(value) {
  const bytes = [];
  let n = BigInt(value);
  while (n >= 0x80n) {
    bytes.push(Number((n & 0x7fn) | 0x80n));
    n >>= 7n;
  }
  bytes.push(Number(n));
  return Buffer.from(bytes);
}

function encodeKey(field, wire) {
  return encodeVarint((field << 3) | wire);
}

function encodeBytes(field, data) {
  const buf = Buffer.isBuffer(data) ? data : Buffer.from(data);
  return Buffer.concat([encodeKey(field, 2), encodeVarint(buf.length), buf]);
}

function encodeString(field, text) {
  return encodeBytes(field, Buffer.from(String(text), "utf8"));
}

function encodeVarintField(field, value) {
  return Buffer.concat([encodeKey(field, 0), encodeVarint(value)]);
}

function blobOf(data) {
  const bytes = Buffer.isBuffer(data) ? data : Buffer.from(data);
  const blobId = crypto.createHash("sha256").update(bytes).digest();
  return {
    bytes,
    blobId,
    blobIdB64: blobId.toString("base64"),
    dataB64: bytes.toString("base64"),
  };
}

function mimeFor(filePath) {
  const ext = path.extname(filePath).toLowerCase();
  if (ext === ".jpg" || ext === ".jpeg") return "image/jpeg";
  if (ext === ".gif") return "image/gif";
  if (ext === ".webp") return "image/webp";
  return "image/png";
}

function selectedImage(filePath, imageBlob) {
  return Buffer.concat([
    encodeBytes(1, imageBlob.blobId),
    encodeString(2, crypto.randomUUID()),
    encodeString(3, filePath),
    encodeString(7, mimeFor(filePath)),
  ]);
}

function userMessage(text, now, images) {
  const parts = [encodeString(1, text || "")];
  if (images.length > 0) {
    const context = Buffer.concat(images.map((image) => encodeBytes(1, image)));
    parts.push(encodeBytes(3, context));
  } else {
    parts.push(encodeBytes(3, Buffer.alloc(0)));
  }
  parts.push(encodeVarintField(25, now), encodeVarintField(26, now));
  return Buffer.concat(parts);
}

function assistantStep(text, now) {
  const message = Buffer.concat([
    encodeString(1, text),
    encodeVarintField(2, now),
    encodeVarintField(3, now + 1),
  ]);
  return encodeBytes(1, message);
}

function turnBlob(userId, steps) {
  const parts = [encodeBytes(1, userId)];
  let sawAssistant = false;
  steps.forEach((step, index) => {
    parts.push(encodeBytes(2, step.id));
    if (step.assistant) {
      parts.push(encodeVarintField(13, index));
      sawAssistant = true;
    }
  });
  if (sawAssistant) parts.push(encodeVarintField(14, 1));
  return encodeBytes(1, Buffer.concat(parts));
}

function toolResultSuccess(fields) {
  return encodeBytes(1, Buffer.concat(fields));
}

function toolOutput(event) {
  let text = String(event.result || "").trim();
  const saved = text.match(/Full output saved to:\s*(.+)/);
  if (saved) {
    const filePath = saved[1].trim();
    if (filePath && fs.existsSync(filePath)) {
      text = fs.readFileSync(filePath, "utf8");
    }
  }
  if (text.length > 500000) {
    text = text.slice(0, 500000) + "\n...[truncated]";
  }
  return text;
}

function searchReferences(result) {
  const refs = [];
  const seen = new Set();
  const add = (title, url) => {
    const cleanUrl = String(url || "").trim();
    if (!cleanUrl || seen.has(cleanUrl)) return;
    seen.add(cleanUrl);
    refs.push({ title: String(title || cleanUrl).trim(), url: cleanUrl });
  };
  const marker = result.indexOf("Links:");
  if (marker >= 0) {
    const start = result.indexOf("[", marker);
    if (start >= 0) {
      let depth = 0;
      let end = -1;
      for (let index = start; index < result.length; index += 1) {
        const char = result[index];
        if (char === "[") depth += 1;
        else if (char === "]") {
          depth -= 1;
          if (depth === 0) {
            end = index;
            break;
          }
        }
      }
      if (end > start) {
        try {
          const parsed = JSON.parse(result.slice(start, end + 1));
          if (Array.isArray(parsed)) {
            for (const item of parsed) add(item && item.title, item && item.url);
          }
        } catch (error) {
          // Fall through to markdown links when the saved result is not JSON.
        }
      }
    }
  }
  if (refs.length > 0) return refs;
  const markdown = /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;
  let match = markdown.exec(result);
  while (match) {
    add(match[1], match[2]);
    match = markdown.exec(result);
  }
  return refs;
}

function webSearchCall(event, callId) {
  const query = String((event.input || {}).query || (event.input || {}).search_term || "");
  const args = Buffer.concat([encodeString(1, query), encodeString(2, callId)]);
  const references = searchReferences(toolOutput(event)).map((item) =>
    encodeBytes(1, Buffer.concat([encodeString(1, item.title), encodeString(2, item.url)]))
  );
  const result = toolResultSuccess(references);
  return encodeBytes(18, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function webFetchCall(event, callId) {
  const url = String((event.input || {}).url || "");
  const args = Buffer.concat([encodeString(1, url), encodeString(2, callId)]);
  const output = toolOutput(event) || "Fetched.";
  const result = toolResultSuccess([encodeString(1, url), encodeString(2, output)]);
  return encodeBytes(37, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function shellCall(event, callId) {
  const input = event.input || {};
  const command = String(input.command || "");
  const cwd = String(input.working_directory || input.cwd || "");
  const description = String(input.description || "");
  const args = Buffer.concat([
    encodeString(1, command),
    encodeString(2, cwd),
    encodeString(4, callId),
  ]);
  const success = Buffer.concat([
    encodeString(1, command),
    encodeString(2, cwd),
    encodeString(5, toolOutput(event) || "Done."),
  ]);
  const result = toolResultSuccess([success]);
  const call = Buffer.concat([
    encodeBytes(1, args),
    encodeBytes(2, result),
    description ? encodeString(3, description) : Buffer.alloc(0),
  ]);
  return encodeBytes(1, call);
}

function readCall(event, callId) {
  const filePath = String((event.input || {}).file_path || (event.input || {}).path || "");
  const args = encodeString(1, filePath);
  const success = Buffer.concat([encodeString(7, filePath), encodeString(1, toolOutput(event) || "Read.")]);
  const result = toolResultSuccess([success]);
  return encodeBytes(8, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function globCall(event, callId) {
  const input = event.input || {};
  const args = Buffer.concat([
    input.path ? encodeString(1, String(input.path)) : Buffer.alloc(0),
    encodeString(2, String(input.pattern || input.glob_pattern || "")),
  ]);
  const result = toolResultSuccess([]);
  return encodeBytes(4, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function grepCall(event, callId) {
  const input = event.input || {};
  const args = Buffer.concat([
    encodeString(1, String(input.pattern || "")),
    input.path ? encodeString(2, String(input.path)) : Buffer.alloc(0),
    encodeString(12, callId),
  ]);
  const result = toolResultSuccess([]);
  return encodeBytes(5, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function editCall(event, callId) {
  const input = event.input || {};
  const filePath = String(input.file_path || input.path || "");
  const args = encodeString(1, filePath);
  const success = encodeString(1, filePath);
  const result = toolResultSuccess([success]);
  return encodeBytes(12, Buffer.concat([encodeBytes(1, args), encodeBytes(2, result)]));
}

function loadToolsCall(event, callId) {
  const query = String((event.input || {}).query || "WebSearch");
  const loaded = query.replace(/^select:/, "").trim() || "tools";
  const detail = loaded === "WebSearch" ? "Search web" : loaded;
  const description = `Loaded tools ${detail}`;
  const args = Buffer.concat([
    encodeString(1, detail),
    encodeString(3, callId),
    encodeString(4, "Claude"),
    encodeString(5, detail),
  ]);
  const textItem = encodeBytes(1, encodeString(1, toolOutput(event) || "Done."));
  const success = encodeBytes(1, textItem);
  const result = toolResultSuccess([success]);
  const call = Buffer.concat([
    encodeBytes(1, args),
    encodeBytes(2, result),
    encodeString(3, description),
  ]);
  return encodeBytes(15, call);
}

function mcpCall(event, callId) {
  const name = String(event.name || "tool");
  const args = Buffer.concat([
    encodeString(1, name),
    encodeString(3, callId),
    encodeString(5, name),
  ]);
  const textItem = encodeBytes(1, encodeString(1, toolOutput(event) || "Done."));
  const success = encodeBytes(1, textItem);
  const result = toolResultSuccess([success]);
  const call = Buffer.concat([
    encodeBytes(1, args),
    encodeBytes(2, result),
    encodeString(3, name),
  ]);
  return encodeBytes(15, call);
}

function toolStep(event, now) {
  const callId = String(event.uuid || crypto.randomUUID());
  const name = String(event.name || "");
  let body;
  if (name === "WebSearch") body = webSearchCall(event, callId);
  else if (name === "WebFetch") body = webFetchCall(event, callId);
  else if (name === "PowerShell" || name === "Bash" || name === "Shell") body = shellCall(event, callId);
  else if (name === "Read") body = readCall(event, callId);
  else if (name === "Glob") body = globCall(event, callId);
  else if (name === "Grep") body = grepCall(event, callId);
  else if (name === "Edit" || name === "Write" || name === "StrReplace") body = editCall(event, callId);
  else if (name === "ToolSearch") body = loadToolsCall(event, callId);
  else body = mcpCall(event, callId);
  const toolCall = Buffer.concat([
    body,
    encodeString(57, callId),
    encodeVarintField(59, now),
    encodeVarintField(60, now + 1),
  ]);
  return encodeBytes(2, toolCall);
}

function promptBlob(role, text) {
  return blobOf(
    Buffer.from(JSON.stringify({ role, content: [{ type: "text", text }] }), "utf8")
  );
}

function groupTurns(events) {
  const turns = [];
  let current = null;
  const startTurn = (user) => {
    current = { user, steps: [] };
    turns.push(current);
  };
  for (const event of events) {
    if (event.role === "user") {
      startTurn(event);
      continue;
    }
    if (!current) {
      startTurn({ role: "user", text: "(continued)", images: [] });
    }
    if (event.role === "assistant" && event.text) {
      current.steps.push({ kind: "assistant", text: String(event.text) });
    } else if (event.role === "summary" && event.text) {
      current.steps.push({ kind: "assistant", text: String(event.text) });
    } else if (event.role === "tool") {
      current.steps.push({ kind: "tool", event });
    }
  }
  return turns.filter((turn) => turn.user);
}

function loadClaudeView(sessionId) {
  const outDir = path.join(os.tmpdir(), `claude-shared-fill-${sessionId}`);
  const result = spawnSync(
    "python",
    [helper, "events", "--session", sessionId, "--out-dir", outDir],
    { encoding: "utf8", windowsHide: true }
  );
  if (result.status !== 0) {
    throw new Error((result.stderr || result.stdout || "events failed").trim());
  }
  const summary = JSON.parse(result.stdout);
  const view = JSON.parse(fs.readFileSync(summary.eventsFile, "utf8"));
  return view;
}

async function putBlobs(pipe, clientInstanceId, sessionId, blobs) {
  for (let index = 0; index < blobs.length; index += 32) {
    const chunk = blobs.slice(index, index + 32);
    const put = await call(pipe, clientInstanceId, "PutSessionBlobs", {
      sessionId,
      blobs: chunk.map((blob) => ({ blobId: blob.blobIdB64, data: blob.dataB64 })),
    });
    if (put.status !== 200) {
      throw new Error(`PutSessionBlobs failed: ${put.status} ${put.body}`);
    }
  }
}

async function fillNewChat() {
  const sessionIdArg = argValue("--session");
  if (!sessionIdArg) {
    throw new Error("Pass --session with the Claude session id.");
  }
  const view = loadClaudeView(sessionIdArg);
  const turns = groupTurns(view.events || []);
  if (turns.length === 0) {
    throw new Error("The Claude session has no turns to fill.");
  }

  const pipe = findPipe();
  const clientInstanceId = findClientInstanceId();
  const cursorSessionId = crypto.randomUUID();
  const workspace = view.cwd || process.cwd();
  const created = await call(pipe, clientInstanceId, "CreateSession", {
    sessionId: cursorSessionId,
    clientInstanceId,
    sessionOptions: { workspacePaths: [workspace] },
    local: {},
  });
  if (created.status !== 200) {
    throw new Error(`CreateSession failed: ${created.status} ${created.body}`);
  }

  const blobs = [];
  const promptIds = [];
  const turnIds = [];
  const nowBase = Date.now();

  turns.forEach((turn, turnIndex) => {
    const now = nowBase + turnIndex * 10;
    const imageBlobs = [];
    const imageMessages = [];
    for (const imagePath of turn.user.images || []) {
      if (!imagePath || !fs.existsSync(imagePath)) continue;
      const imageBlob = blobOf(fs.readFileSync(imagePath));
      blobs.push(imageBlob);
      imageBlobs.push(imageBlob);
      imageMessages.push(selectedImage(imagePath, imageBlob));
    }
    const userText = turn.user.text || (imageMessages.length ? "[image]" : "");
    const userBlob = blobOf(userMessage(userText, now, imageMessages));
    blobs.push(userBlob);
    const stepRecords = [];
    const assistantTexts = [];
    const steps = turn.steps.length ? turn.steps : [{ kind: "assistant", text: "(no assistant reply)" }];
    steps.forEach((step, stepIndex) => {
      const stepNow = now + 1 + stepIndex;
      if (step.kind === "tool") {
        const stepBlob = blobOf(toolStep(step.event, stepNow));
        blobs.push(stepBlob);
        stepRecords.push({ id: stepBlob.blobId, assistant: false });
        return;
      }
      const text = String(step.text || "").trim();
      if (!text) return;
      assistantTexts.push(text);
      const stepBlob = blobOf(assistantStep(text, stepNow));
      blobs.push(stepBlob);
      stepRecords.push({ id: stepBlob.blobId, assistant: true });
    });
    if (stepRecords.length === 0) {
      const stepBlob = blobOf(assistantStep("(no assistant reply)", now + 1));
      blobs.push(stepBlob);
      stepRecords.push({ id: stepBlob.blobId, assistant: true });
    }
    const turnRecord = blobOf(turnBlob(userBlob.blobId, stepRecords));
    blobs.push(turnRecord);
    turnIds.push(turnRecord.blobIdB64);

    const assistantText = assistantTexts.join("\n\n").trim() || "(no assistant reply)";
    const userPrompt = promptBlob("user", userText);
    const assistantPrompt = promptBlob("assistant", assistantText);
    blobs.push(userPrompt, assistantPrompt);
    promptIds.push(userPrompt.blobIdB64, assistantPrompt.blobIdB64);
  });

  await putBlobs(pipe, clientInstanceId, cursorSessionId, blobs);
  const reconciled = await call(pipe, clientInstanceId, "ReconcileSessionHistory", {
    sessionId: cursorSessionId,
    history: {
      rootPromptMessagesJson: promptIds,
      turns: turnIds,
    },
  });
  if (reconciled.status !== 200 || !String(reconciled.body).includes("RESULT_CAUGHT_UP")) {
    throw new Error(`ReconcileSessionHistory failed: ${reconciled.status} ${reconciled.body}`);
  }

  const title = view.title || "Claude chat";
  const titled = await call(pipe, clientInstanceId, "SetSessionTitle", {
    sessionId: cursorSessionId,
    title,
  });
  if (titled.status !== 200) {
    throw new Error(`SetSessionTitle failed: ${titled.status} ${titled.body}`);
  }

  console.log(
    JSON.stringify(
      {
        cursorChatId: cursorSessionId,
        title,
        claudeSessionId: view.sessionId,
        cwd: workspace,
        userTurns: turns.length,
        promptMessages: promptIds.length,
        filled: true,
      },
      null,
      2
    )
  );
}

module.exports = {
  argValue,
  findPipe,
  findClientInstanceId,
  call,
  blobOf,
  userMessage,
  assistantStep,
  turnBlob,
  toolStep,
  promptBlob,
  groupTurns,
  putBlobs,
  selectedImage,
};

if (require.main === module) {
  fillNewChat().catch((error) => {
    console.error(error.message || error);
    process.exitCode = 1;
  });
}
