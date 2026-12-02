"use strict";

import { workspaceIsActive } from "/static/js/analysis-workspace.js";
import { loadLlmProfile } from "/static/js/analysis-llm.js";
import {
  ANALYSIS_DEPTH,
  DEFAULT_TIME_BUDGET_MS,
  TIME_BUDGET_OPTIONS,
  UNLIMITED_TIME_BUDGET,
  normalizeTimeBudget,
} from "/static/js/analysis-config.js";
import { formatTimeBudget } from "/static/js/analysis-provenance.js";
import { readMessages } from "/static/js/ui-messages.js";

const STORAGE_KEY = "chessfen.analysis.settings.v1";
const DEFAULTS = {
  multipv: 3,
  resource: "lite",
  timeBudget: DEFAULT_TIME_BUDGET_MS,
};

function readStoredSettings() {
  try {
    const stored = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
    return stored && typeof stored === "object" ? stored : {};
  } catch (error) {
    return {};
  }
}

export function loadAnalysisSettings() {
  const stored = readStoredSettings();
  return {
    multipv:
      Number.isInteger(stored.multipv) && stored.multipv >= 1 && stored.multipv <= 5
        ? stored.multipv
        : DEFAULTS.multipv,
    resource: stored.resource === "full" ? "full" : "lite",
    timeBudget: normalizeTimeBudget(stored.timeBudget),
  };
}

export function saveAnalysisSettings(settings) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
  } catch (error) {
    /* Settings persistence is optional. */
  }
}

export function bindAnalysisSettings(root, onChange, beforeChange = null) {
  if (!root) {
    return null;
  }
  const multipv = root.querySelector("[data-setting-multipv]");
  const resource = root.querySelector("[data-setting-resource]");
  const timeBudget = root.querySelector("[data-setting-time-budget]");
  const warning = root.querySelector("[data-setting-resource-warning]");
  const provenance = root.querySelector("[data-engine-provenance]");
  const uiText = readMessages("ui-message");
  let settings = loadAnalysisSettings();

  function paintBudgetOptions() {
    if (!timeBudget) {
      return;
    }
    const values = [
      ...TIME_BUDGET_OPTIONS.map(String),
      UNLIMITED_TIME_BUDGET,
    ];
    timeBudget.replaceChildren(
      ...values.map((value) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent =
          value === UNLIMITED_TIME_BUDGET
            ? root.dataset.budgetUnlimited || "Unlimited"
            : `${value} ms`;
        return option;
      })
    );
  }

  function paint() {
    multipv.value = String(settings.multipv);
    resource.value = settings.resource;
    if (timeBudget) {
      timeBudget.value =
        settings.timeBudget === null
          ? UNLIMITED_TIME_BUDGET
          : String(settings.timeBudget);
    }
    warning.hidden = settings.resource !== "full";
    const resourceLabel =
      settings.resource === "full"
        ? root.dataset.resourceFull || "Full"
        : root.dataset.resourceLite || "Lite";
    const budgetLabel = formatTimeBudget(settings.timeBudget, {
      unlimited: root.dataset.budgetUnlimited || "Unlimited",
    });
    provenance.textContent =
      `${root.dataset.engineVersion || "Stockfish 19"} · ` +
      `${resourceLabel} · ${uiText.depth} ${ANALYSIS_DEPTH} · ` +
      `${uiText.time_budget} ${budgetLabel}`;
  }

  function changed() {
    const next = {
      multipv: Number.parseInt(multipv.value, 10),
      resource: resource.value === "full" ? "full" : "lite",
      timeBudget: timeBudget
        ? normalizeTimeBudget(timeBudget.value)
        : DEFAULTS.timeBudget,
    };
    if (beforeChange && !beforeChange(next)) {
      paint();
      return;
    }
    settings = next;
    saveAnalysisSettings(settings);
    paint();
    onChange?.(settings);
  }

  multipv.addEventListener("change", changed);
  resource.addEventListener("change", changed);
  timeBudget?.addEventListener("change", changed);
  paintBudgetOptions();
  paint();
  return { current: () => settings };
}



function initializeAnalysisSettings() {
  const root = document.querySelector("[data-analysis-settings]");
  if (!root) return;
  const uiText = readMessages("ui-message");
  const isPositionPage = Boolean(document.querySelector("[data-analysis-root]"));
  const isGamePage = Boolean(document.querySelector("[data-game-root]"));
  const profileSummary = document.querySelector(
    "[data-llm-config-summary]"
  );
  const emptySummary = document.querySelector(
    "[data-llm-summary-empty]"
  );
  const profile = loadLlmProfile();
  if (profileSummary) {
    profileSummary.textContent = profile
      ? `${profile.provider} · ${profile.model} · ` +
        `${profile.language}/${profile.audience}`
      : emptySummary?.textContent || "";
  }
  bindAnalysisSettings(
    root,
    (settings) => {
      if (isPositionPage || isGamePage) {
        window.dispatchEvent(
          new CustomEvent("chessfen:analysis-settings-changed", {
            detail: settings,
          })
        );
      } else {
        const runtime = document.querySelector("[data-engine-runtime]");
        if (runtime) {
          runtime.textContent = uiText.settings_saved_reopen;
        }
      }
    },
    () =>
      !workspaceIsActive() ||
      window.confirm(uiText.settings_reopen_confirm)
  );
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeAnalysisSettings);
} else {
  initializeAnalysisSettings();
}
