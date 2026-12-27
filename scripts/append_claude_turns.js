#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const http2 = require("node:http2");
const net = require("node:net");
const {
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
} = require("./create_filled_chat.js");

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function cleanUserText(text) {
  const raw = String(text || "");
  const start = raw.indexOf("<user_query>");
  const end = raw.indexOf("</user_query>");
  if (start >= 0 && end > start) {
    return raw.slice(start + "<user_query>".length, end).trim();
  }
  return raw.trim();
}

async function historyUserTexts(cursorChat, history) {
  const pipe = findPipe();
  const clientInstanceId = findClientInstanceId();
  const promptIds = history.promptIds || [];
  const users = [];
  for (let index = 0; index < promptIds.length; index += 20) {
    const chunk = promptIds.slice(index, index + 20);
    const got = await call(pipe, clientInstanceId, "GetSessionBlobs", {
      sessionId: cursorChat,
      blobIds: chunk,
    });
    if (got.status !== 200) {
      throw new Error(`GetSessionBlobs failed: ${got.status} ${got.body}`);
    }
    const body = JSON.parse(got.body || "{}");
    const blobs = body.blobs || body.sessionBlobs || [];
    const byId = new Map(blobs.map((blob) => [blob.blobId || blob.blobIdB64, blob]));
    for (const id of chunk) {
      const blob = byId.get(id);
      if (!blob) continue;
      const data = Buffer.from(blob.data || blob.dataB64 || "", "base64").toString("utf8");
      try {
        const parsed = JSON.parse(data);
        if (parsed.role !== "user") continue;
        const text = (parsed.content || []).map((part) => part.text || "").join("\n");
        const cleaned = cleanUserText(text);
        if (cleaned) users.push(cleaned);
      } catch (error) {
        // Skip blobs that are not prompt JSON.
      }
    }
  }
  return users;
}

function turnsMissingFromHistory(turns, historyUsers) {
  const remaining = new Map();
  for (const text of historyUsers) {
    remaining.set(text, (remaining.get(text) || 0) + 1);
  }
  return turns.filter((turn) => {
    const text = cleanUserText(turn.user && turn.user.text);
    const count = remaining.get(text) || 0;
    if (count > 0) {
      remaining.set(text, count - 1);
      return false;
    }
    return true;
  });
}

async function readHistory(cursorChat) {
  const pipe = findPipe();
  const clientInstanceId = findClientInstanceId();
  const raw = await new Promise((resolve, reject) => {
    const client = http2.connect("http://localhost", {
      createConnection: () => net.connect(pipe),
    });
    client.on("error", reject);
    const req = client.request({
      ":method": "POST",
      ":path": "/agent.v1.AgentHostService/AttachSession",
      "content-type": "application/connect+json",
      "connect-protocol-version": "1",
      "x-agent-host-caller-client-instance-id": clientInstanceId,
    });
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      client.close();
      resolve(Buffer.concat(chunks));
    });
    req.on("error", reject);
    const payload = Buffer.from(
      JSON.stringify({
        sessionId: cursorChat,
        clientInstanceId,
        includeSavedConversationState: true,
      }),
      "utf8"
    );
    const frame = Buffer.alloc(5 + payload.length);
    frame.writeUInt8(0, 0);
    frame.writeUInt32BE(payload.length, 1);
    payload.copy(frame, 5);
    req.end(frame);
    setTimeout(() => {
      req.close();
      client.close();
      resolve(Buffer.concat(chunks));
    }, 4000);
  });
  let offset = 0;
  let state = null;
  while (offset + 5 <= raw.length) {
    const length = raw.readUInt32BE(offset + 1);
    const json = raw.subarray(offset + 5, offset + 5 + length).toString("utf8");
    offset += 5 + length;
    try {
      const event = JSON.parse(json);
      if (event.conversationState) state = event.conversationState;
    } catch (error) {
      // Ignore a trailing partial frame.
    }
  }
  if (!state || !Array.isArray(state.turns) || !Array.isArray(state.rootPromptMessagesJson)) {
    throw new Error("Could not read this Cursor chat's history.");
  }
  return {
    turnIds: state.turns,
    promptIds: state.rootPromptMessagesJson,
    summary: state.summary || null,
    summaryArchive: state.summaryArchive || null,
    summaryArchives: state.summaryArchives || [],
  };
}

(async () => {
  const cursorChat = argValue("--cursor-chat");
  const eventsFile = argValue("--events");
  if (!cursorChat) {
    throw new Error("Pass --cursor-chat.");
  }
  const history = await readHistory(cursorChat);
  if (process.argv.includes("--print-history")) {
    console.log(JSON.stringify(history));
    return;
  }
  if (process.argv.includes("--print-users")) {
    console.log(JSON.stringify({ users: await historyUserTexts(cursorChat, history) }));
    return;
  }
  if (process.argv.includes("--print-busy")) {
    const pipe = findPipe();
    const clientInstanceId = findClientInstanceId();
    const nextHistory = {
      rootPromptMessagesJson: history.promptIds,
      turns: history.turnIds,
    };
    if (history.summary) nextHistory.summary = history.summary;
    if (history.summaryArchive) nextHistory.summaryArchive = history.summaryArchive;
    if (history.summaryArchives && history.summaryArchives.length) {
      nextHistory.summaryArchives = history.summaryArchives;
    }
    const reconciled = await call(pipe, clientInstanceId, "ReconcileSessionHistory", {
      sessionId: cursorChat,
      history: nextHistory,
    });
    const body = String(reconciled.body || "");
    let result = "";
    try {
      result = String(JSON.parse(body).result || "");
    } catch (error) {
      result = body;
    }
    const busy = result.includes("BUSY") || body.includes("BUSY") || body.includes("RESULT_BUSY");
    console.log(JSON.stringify({ busy, status: reconciled.status, result }));
    return;
  }
  if (!eventsFile) {
    throw new Error("Pass --events.");
  }
  const view = JSON.parse(fs.readFileSync(eventsFile, "utf8"));
  const turns = turnsMissingFromHistory(
    groupTurns(view.events || []),
    await historyUserTexts(cursorChat, history)
  );
  if (turns.length === 0) {
    console.log(JSON.stringify({ appended: 0, cursorChatId: cursorChat, userTurns: [] }));
    return;
  }

  const pipe = findPipe();
  const clientInstanceId = findClientInstanceId();
  const blobs = [];
  const promptIds = [...(history.promptIds || [])];
  const turnIds = [...(history.turnIds || [])];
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

  await putBlobs(pipe, clientInstanceId, cursorChat, blobs);
  let reconciled = null;
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const nextHistory = {
      rootPromptMessagesJson: promptIds,
      turns: turnIds,
    };
    if (history.summary) nextHistory.summary = history.summary;
    if (history.summaryArchive) nextHistory.summaryArchive = history.summaryArchive;
    if (history.summaryArchives && history.summaryArchives.length) {
      nextHistory.summaryArchives = history.summaryArchives;
    }
    reconciled = await call(pipe, clientInstanceId, "ReconcileSessionHistory", {
      sessionId: cursorChat,
      history: nextHistory,
    });
    if (reconciled.status === 200 && String(reconciled.body).includes("RESULT_CAUGHT_UP")) {
      break;
    }
    if (String(reconciled.body).includes("BUSY") || String(reconciled.body).includes("RESULT_BUSY")) {
      await sleep(250);
      continue;
    }
    throw new Error(`ReconcileSessionHistory failed: ${reconciled.status} ${reconciled.body}`);
  }
  if (!reconciled || !String(reconciled.body).includes("RESULT_CAUGHT_UP")) {
    throw new Error(`ReconcileSessionHistory failed: ${reconciled && reconciled.status} ${reconciled && reconciled.body}`);
  }
  console.log(
    JSON.stringify(
      {
        cursorChatId: cursorChat,
        appended: turns.length,
        userTurns: turns.map((turn) => turn.user.text || ""),
      },
      null,
      2
    )
  );
})().catch((error) => {
  console.error(error.message || error);
  process.exitCode = 1;
});
