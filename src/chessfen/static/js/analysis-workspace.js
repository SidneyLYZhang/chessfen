"use strict";

const DB_NAME = "chessfen-analysis";
const STORE = "workspaces";
const RECORD_ID = "current";
const UNIFIED_RECORD_ID = "unified-current";
const ACTIVE_MARKER = "chessfen.analysis.workspace.active";
const MIGRATION_MARKER = "chessfen.analysis.workspace.legacy-migrated";
const VERSION = 1;
const UNIFIED_VERSION = 2;

export function emptyUnifiedWorkspace() {
  return {
    drafts: {
      position: { fen: "", move: "" },
      game: { pgn: "", gameIndex: "" },
    },
    current: null,
  };
}

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = window.indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE)) {
        database.createObjectStore(STORE, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("idb_open"));
  });
}

async function withStore(mode, action) {
  const database = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction(STORE, mode);
      const store = transaction.objectStore(STORE);
      let result;
      try {
        result = action(store);
      } catch (error) {
        reject(error);
        return;
      }
      transaction.oncomplete = () => resolve(result);
      transaction.onerror = () => reject(transaction.error || new Error("idb"));
      transaction.onabort = () => reject(transaction.error || new Error("idb"));
    });
  } finally {
    database.close();
  }
}

async function readRecord(key) {
  const database = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction(STORE, "readonly");
      const request = transaction.objectStore(STORE).get(key);
      request.onsuccess = () => resolve(request.result || null);
      request.onerror = () =>
        reject(request.error || new Error("idb_read"));
    });
  } finally {
    database.close();
  }
}

export async function saveWorkspace(record) {
  const payload = {
    ...record,
    id: RECORD_ID,
    version: VERSION,
    updatedAt: Date.now(),
  };
  try {
    await withStore("readwrite", (store) => {
      store.put(payload);
      return payload;
    });
    window.localStorage.setItem(ACTIVE_MARKER, "1");
    return { ok: true };
  } catch (error) {
    return { ok: false, code: "workspace_save_failed" };
  }
}

export async function loadWorkspace() {
  try {
    const record = await readRecord(RECORD_ID);
    if (!record) {
      return { ok: true, record: null };
    }
    if (
      record.version !== VERSION ||
      !["position", "game"].includes(record.kind) ||
      record.input === null ||
      typeof record.input !== "object"
    ) {
      return { ok: false, code: "workspace_corrupt", record: null };
    }
    return { ok: true, record };
  } catch (error) {
    return { ok: false, code: "workspace_read_failed", record: null };
  }
}

export async function clearWorkspace() {
  try {
    await withStore("readwrite", (store) => store.delete(RECORD_ID));
  } catch (error) {
    return { ok: false, code: "workspace_clear_failed" };
  }
  window.localStorage.removeItem(ACTIVE_MARKER);
  return { ok: true };
}

function validUnifiedRecord(record) {
  return (
    record &&
    record.version === UNIFIED_VERSION &&
    record.drafts &&
    typeof record.drafts === "object" &&
    record.drafts.position &&
    record.drafts.game &&
    (record.current === null || typeof record.current === "object")
  );
}

function normalizedUnified(record) {
  const base = emptyUnifiedWorkspace();
  return {
    version: UNIFIED_VERSION,
    drafts: {
      position: {
        fen: String(record?.drafts?.position?.fen || ""),
        move: String(record?.drafts?.position?.move || ""),
      },
      game: {
        pgn: String(record?.drafts?.game?.pgn || ""),
        gameIndex: String(record?.drafts?.game?.gameIndex || ""),
      },
    },
    current: record?.current ?? base.current,
    preferences:
      record?.preferences && typeof record.preferences === "object"
        ? record.preferences
        : {},
  };
}

export async function saveUnifiedWorkspace(record) {
  const payload = {
    ...normalizedUnified(record),
    id: UNIFIED_RECORD_ID,
    version: UNIFIED_VERSION,
    updatedAt: Date.now(),
  };
  try {
    await withStore("readwrite", (store) => {
      store.put(payload);
      return payload;
    });
    window.localStorage.setItem(ACTIVE_MARKER, "1");
    window.localStorage.setItem(MIGRATION_MARKER, "1");
    return { ok: true, record: payload };
  } catch (error) {
    return { ok: false, code: "workspace_save_failed" };
  }
}

export async function loadUnifiedWorkspace() {
  try {
    const record = await readRecord(UNIFIED_RECORD_ID);
    if (!record) {
      return { ok: true, record: null };
    }
    if (!validUnifiedRecord(record)) {
      return { ok: false, code: "workspace_corrupt", record: null };
    }
    return { ok: true, record: normalizedUnified(record) };
  } catch (error) {
    return { ok: false, code: "workspace_read_failed", record: null };
  }
}

export async function loadOrMigrateUnifiedWorkspace() {
  const unified = await loadUnifiedWorkspace();
  if (!unified.ok || unified.record) {
    return { ...unified, migrated: false };
  }
  if (window.localStorage.getItem(MIGRATION_MARKER) === "1") {
    return { ok: true, record: null, migrated: false };
  }
  const legacy = await loadWorkspace();
  if (!legacy.ok) {
    return { ...legacy, migrated: false };
  }
  if (!legacy.record) {
    return { ok: true, record: null, migrated: false };
  }
  const record = emptyUnifiedWorkspace();
  if (legacy.record.kind === "position") {
    record.drafts.position = {
      fen: String(legacy.record.input?.fen || ""),
      move: String(legacy.record.input?.move || ""),
    };
  } else if (legacy.record.kind === "game") {
    record.drafts.game = {
      pgn: String(legacy.record.input?.pgn || ""),
      gameIndex: String(legacy.record.input?.gameIndex || ""),
    };
  }
  record.preferences = {
    settings: legacy.record.settings || null,
    presentation: legacy.record.presentation || null,
  };
  const saved = await saveUnifiedWorkspace(record);
  if (!saved.ok) {
    return saved;
  }
  if (legacy.record.kind === "position") {
    try {
      await withStore("readwrite", (store) => store.delete(RECORD_ID));
    } catch (error) {
      return { ok: false, code: "workspace_clear_failed" };
    }
  }
  return {
    ok: true,
    record: saved.record,
    migrated: true,
  };
}

export async function clearUnifiedWorkspace() {
  const legacy = await loadWorkspace();
  try {
    await withStore(
      "readwrite",
      (store) => {
        store.delete(UNIFIED_RECORD_ID);
        if (legacy.ok && legacy.record?.kind === "position") {
          store.delete(RECORD_ID);
        }
      }
    );
  } catch (error) {
    return { ok: false, code: "workspace_clear_failed" };
  }
  if (!legacy.ok || legacy.record?.kind !== "game") {
    window.localStorage.removeItem(ACTIVE_MARKER);
  }
  return { ok: true };
}

export function workspaceIsActive() {
  return window.localStorage.getItem(ACTIVE_MARKER) === "1";
}

export const SEARCH_PRESETS = {
  fast: { depth: 14, movetime: 1000 },
  standard: { depth: 18, movetime: 2000 },
  deep: { depth: 22, movetime: 4000 },
};

export function engineSnapshot(
  settings,
  runtime = "single-threaded",
  mixed = false,
  fallback = false
) {
  const presets = {
    fast: { depth: 14, movetime: 1000 },
    standard: { depth: 18, movetime: 2000 },
    deep: { depth: 22, movetime: 4000 },
  };
  const preset = Object.hasOwn(presets, settings.preset)
    ? settings.preset
    : "standard";
  return {
    name: "Stockfish",
    version: "19.0.1",
    resource: settings.resource === "full" ? "full" : "lite",
    runtime,
    mixed: Boolean(mixed),
    fallback: Boolean(fallback),
    preset,
    multipv: settings.multipv,
    depth: presets[preset].depth,
    movetime: presets[preset].movetime,
  };
}

export function engineSettingsCompatible(
  saved,
  settings,
  runtime = "single-threaded"
) {
  if (!saved) {
    return true;
  }
  const current = engineSnapshot(settings, runtime);
  return (
    saved.version === current.version &&
    saved.resource === current.resource &&
    (saved.mixed === true ||
      saved.fallback === true ||
      saved.runtime === current.runtime) &&
    saved.preset === current.preset &&
    saved.multipv === current.multipv &&
    saved.depth === current.depth &&
    saved.movetime === current.movetime
  );
}
