"use strict";

import {
  clearUnifiedWorkspace,
  loadOrMigrateUnifiedWorkspace,
  markCurrentResultSource,
  updateUnifiedWorkspace,
} from "/static/js/analysis-workspace.js";
import { readMessages } from "/static/js/ui-messages.js";

async function initializeWorkspaceRestore() {
  const form = document.querySelector(".pgn-form");
  if (!form) {
    return;
  }
  const uiText = readMessages("ui-message");
  const status = document.querySelector("[data-workspace-status]");
  const banner = document.querySelector("[data-workspace-restore]");
  const staleElement = document.querySelector("[data-game-stale]");
  const pgnInput = form.querySelector("#pgn");
  const gameIndexInput = form.querySelector("#game_index");
  const sourceLinks = [
    ...document.querySelectorAll("[data-analysis-source-link]"),
  ];
  let workspaceRecord = null;
  let lastRunInput = null;
  let ready = false;
  let resolveReady = null;
  const readyPromise = new Promise((resolve) => {
    resolveReady = resolve;
  });
  let saveTimer = null;
  let dirty = false;

  function currentGameInput() {
    return {
      pgn: pgnInput?.value || "",
      gameIndex: gameIndexInput
        ? gameIndexInput.value
        : lastRunInput?.gameIndex ||
          workspaceRecord?.drafts.game.gameIndex ||
          "",
    };
  }

  function setStale(value) {
    if (staleElement) {
      staleElement.hidden = !value;
    }
    for (const selector of [
      "[data-game-explanation-generate]",
      "[data-game-batch-preview]",
      "[data-game-summary-retry]",
    ]) {
      const control = document.querySelector(selector);
      if (control) {
        control.disabled = value;
      }
    }
  }

  function syncStale() {
    if (!lastRunInput) {
      setStale(false);
      return;
    }
    const input = currentGameInput();
    setStale(
      input.pgn !== lastRunInput.pgn ||
        input.gameIndex !== lastRunInput.gameIndex
    );
  }

  async function persistDraft() {
    if (!ready) {
      return;
    }
    const draft = currentGameInput();
    const saved = await updateUnifiedWorkspace((record) => {
      record.drafts.game = draft;
      return record;
    });
    if (!saved.ok) {
      if (status) {
        status.textContent = uiText.workspace_unsaved;
        status.hidden = false;
        status.dataset.error = "true";
      }
      return;
    }
    workspaceRecord = saved.record;
    markCurrentResultSource(workspaceRecord.current?.source || null);
    if (status?.dataset.error === "true") {
      status.hidden = true;
      status.dataset.error = "false";
    }
  }

  function scheduleDraftSave() {
    syncStale();
    if (saveTimer !== null) {
      clearTimeout(saveTimer);
    }
    saveTimer = setTimeout(() => {
      saveTimer = null;
      void persistDraft();
    }, 250);
  }

  function openSavedGame(pgn, gameIndex) {
    const next = document.createElement("form");
    next.method = "post";
    next.action = "/analysis?source=game";
    next.enctype = "multipart/form-data";
    next.hidden = true;
    for (const [name, value] of [
      ["pgn", pgn],
      ["game_index", gameIndex || ""],
      ["mode", "open"],
    ]) {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      next.append(input);
    }
    document.body.append(next);
    next.submit();
  }

  for (const input of [pgnInput, gameIndexInput]) {
    const changed = () => {
      dirty = true;
      scheduleDraftSave();
    };
    input?.addEventListener("input", changed);
    input?.addEventListener("change", changed);
  }

  for (const link of sourceLinks) {
    link.addEventListener("click", async (event) => {
      if (link.getAttribute("aria-current") === "page") {
        return;
      }
      event.preventDefault();
      if (saveTimer !== null) {
        clearTimeout(saveTimer);
        saveTimer = null;
      }
      await readyPromise;
      if (dirty || !form.dataset.formError) {
        await persistDraft();
      }
      window.location.assign(link.href);
    });
  }

  const loaded = await loadOrMigrateUnifiedWorkspace();
  try {
    if (!loaded.ok) {
      if (status) {
        status.textContent = uiText.workspace_corrupt;
        status.hidden = false;
        status.dataset.error = "true";
      }
      return;
    }
    workspaceRecord = loaded.record;
    if (!workspaceRecord) {
      return;
    }
    markCurrentResultSource(workspaceRecord.current?.source || null);
    if (pgnInput && !pgnInput.value) {
      pgnInput.value = workspaceRecord.drafts.game.pgn || "";
    }
    if (
      gameIndexInput &&
      form.dataset.gameOpened !== "true" &&
      workspaceRecord.drafts.game.gameIndex
    ) {
      const savedIndex = workspaceRecord.drafts.game.gameIndex;
      const option = [...gameIndexInput.options].find(
        (item) => item.value === savedIndex
      );
      if (option) {
        gameIndexInput.value = savedIndex;
      }
    }
    if (!form.dataset.formError) {
      void persistDraft();
    }
    const current =
      workspaceRecord.current?.source === "game"
        ? workspaceRecord.current
        : null;
    if (loaded.migrated) {
      if (status) {
        status.textContent = uiText.workspace_rules_updated;
        status.hidden = false;
        status.dataset.error = "false";
      }
    }

    const savedPgn =
      current?.input?.pgn || workspaceRecord.drafts.game.pgn || "";
    const gameRoot = document.querySelector("[data-game-root]");
    let sameOpenGame = false;
    if (gameRoot) {
      try {
        const openGame = JSON.parse(gameRoot.dataset.game || "null");
        sameOpenGame = Boolean(
          current?.gameData &&
            openGame?.start_fen === current.gameData.start_fen &&
            openGame?.moves?.length === current.gameData.moves?.length &&
            openGame.moves.every(
              (move, index) =>
                move.uci === current.gameData.moves[index]?.uci
            )
        );
      } catch (error) {
        sameOpenGame = false;
      }
    }
    if (current && gameRoot && sameOpenGame) {
      lastRunInput = current.input || currentGameInput();
      syncStale();
    } else {
      setStale(false);
    }
    if (!banner || !savedPgn || sameOpenGame) {
      return;
    }
    if (gameRoot && !current) {
      return;
    }
    banner.hidden = false;
    banner
      .querySelector("[data-workspace-restore-button]")
      ?.addEventListener("click", () => {
        openSavedGame(
          savedPgn,
          current?.input?.gameIndex ||
            workspaceRecord.drafts.game.gameIndex
        );
      });
    banner
      .querySelector("[data-workspace-discard-button]")
      ?.addEventListener("click", async () => {
        if (!window.confirm(uiText.workspace_discard_confirm)) {
          return;
        }
        await clearUnifiedWorkspace();
        banner.hidden = true;
        setStale(false);
        window.dispatchEvent(
          new CustomEvent("chessfen:game-stale-cleared")
        );
        markCurrentResultSource(null);
        if (status) {
          status.textContent = uiText.workspace_discarded;
          status.hidden = false;
          status.dataset.error = "false";
        }
      });
  } finally {
    ready = true;
    document.documentElement.dataset.gameWorkspaceReady = "true";
    resolveReady?.();
    resolveReady = null;
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeWorkspaceRestore);
} else {
  initializeWorkspaceRestore();
}
