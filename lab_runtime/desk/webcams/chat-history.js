"use strict";

// Conversation text and capture metadata are small. PNG blobs live in IndexedDB.
const ChatHistory = (() => {
  const prefix = "ramman.chat.v2.";
  const deletedPrefix = "ramman.deleted.v2.";
  const activeKey = "ramman.active.v2";
  const legacyKey = "rammanWorkspace";

  function create(mode) {
    return {id: crypto.randomUUID(), createdAt: Date.now(), title: "", mode,
      runId: null, phase: "idle", approvalTurnId: null, turns: []};
  }

  function createTurn(command, label) {
    return {id: crypto.randomUUID(), command, label, status: "pending", messages: []};
  }

  function titleFor(text, mode) {
    const title = text.trim().replace(/\s+/g, " ");
    const command = title.replace(/^(?:(?:can|could|would) you (?:please )?|please )/i, "");
    if (/^(move|preview|approve|pump|cancel|yes|no)(?:\s|[?!.]|$)/i.test(command)) {
      return mode === "printer" ? "Printer session" : "Lab session";
    }
    return title.length > 72 ? title.slice(0, 71) + "…" : title;
  }

  function migrate(entry, createdAt) {
    const thread = create(entry.mode || "simulation");
    thread.createdAt = createdAt;
    let turn;
    for (const message of entry.messages || []) {
      if (typeof message.text !== "string") continue;
      if (message.role === "You" || !turn) {
        turn = createTurn(message.role === "You" ? message.text : "", message.role === "You" ? message.text : "");
        turn.status = "done";
        thread.turns.push(turn);
      }
      if (message.role !== "You") turn.messages.push(message);
    }
    if (!turn) {
      turn = createTurn(entry.title || "", entry.title || "");
      turn.status = "done";
      thread.turns.push(turn);
    }
    thread.title = titleFor(thread.turns[0].label || entry.title || "Lab session", thread.mode);
    if (entry.summary && !turn.messages.length) {
      turn.messages.push({role: "Lab assistant", text: entry.summary});
    }
    thread.runId = entry.runId || null;
    thread.phase = entry.phase || "idle";
    const original = [...thread.turns].reverse().find(item =>
      /^(start|run|move|shorter vessel)\b/i.test(item.label)) || turn;
    if (entry.simulation) original.simulation = entry.simulation;
    if (entry.phase === "awaiting") {
      thread.approvalTurnId = original.id;
      original.preview = true;
    }
    return thread;
  }

  function save(storage, thread) {
    if (storage.getItem(deletedPrefix + thread.id) !== null) return;
    storage.setItem(prefix + thread.id, JSON.stringify(thread));
  }

  function load(storage, session) {
    const legacy = JSON.parse(session.getItem(legacyKey) || "null");
    if (Array.isArray(legacy?.entries)) {
      const now = Date.now();
      const migrated = legacy.entries.map((entry, index) => migrate(entry, now - index));
      for (const thread of migrated) save(storage, thread);
      session.setItem(activeKey, migrated[legacy.active]?.id || "");
      session.removeItem(legacyKey);
    }
    const entries = [];
    for (let index = 0; index < storage.length; index++) {
      const key = storage.key(index);
      if (!key?.startsWith(prefix) || storage.getItem(deletedPrefix + key.slice(prefix.length)) !== null) continue;
      const thread = JSON.parse(storage.getItem(key));
      if (thread && typeof thread.id === "string" && Array.isArray(thread.turns)) entries.push(thread);
    }
    entries.sort((a, b) => b.createdAt - a.createdAt);
    const active = session.getItem(activeKey);
    return {entries, active: active === null ? entries[0] : entries.find(entry => entry.id === active)};
  }

  function remove(storage, entries, thread) {
    const index = entries.indexOf(thread);
    if (index === -1) return;
    // A late reply in another tab must not recreate the deleted conversation.
    storage.setItem(deletedPrefix + thread.id, "1");
    storage.removeItem(prefix + thread.id);
    entries.splice(index, 1);
    return entries[Math.min(index, entries.length - 1)];
  }

  // Only prior textual exchanges can enter an assistant request. Images, device IDs,
  // keepalive tokens and approval controls are deliberately absent.
  function context(thread, turn) {
    const previous = thread.turns.slice(0, thread.turns.indexOf(turn));
    return previous.flatMap(item => {
      const messages = [{role: "user", text: item.label}];
      if (item.status === "done") {
        for (const message of item.messages) {
          messages.push({role: message.role === "Lab assistant" ? "assistant" : "lab", text: message.text});
        }
      }
      return messages;
    }).slice(-10).map(message => ({role: message.role, text: message.text.slice(0, 1200)}));
  }

  return {create, createTurn, titleFor, load, save, remove, context, activeKey, prefix, deletedPrefix};
})();

if (typeof module !== "undefined") module.exports = ChatHistory;
