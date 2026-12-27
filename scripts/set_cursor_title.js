#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const http2 = require("node:http2");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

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
  const helper = path.join(__dirname, "claude_shared.py");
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

(async () => {
  const cursorChatId = argValue("--cursor-chat");
  const title = argValue("--title");
  if (!cursorChatId || !title) {
    throw new Error("Pass --cursor-chat and --title.");
  }
  const pipe = findPipe();
  const clientInstanceId = findClientInstanceId();
  const titled = await call(pipe, clientInstanceId, "SetSessionTitle", {
    sessionId: cursorChatId,
    title,
  });
  if (titled.status !== 200) {
    throw new Error(`SetSessionTitle failed: ${titled.status} ${titled.body}`);
  }
  console.log(JSON.stringify({ cursorChatId, title, renamed: true }));
})().catch((error) => {
  console.error(error.message || error);
  process.exitCode = 1;
});
