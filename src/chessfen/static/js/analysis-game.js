"use strict";

import {
  llmUnlocked,
  loadLlmProfile,
  lockLlm,
  profileRequestReady,
  llmFailureMessage,
  explanationFingerprint,
  explanationCacheState,
  finalizeNoOmission,
  requestExplanation,
  requestKeyPlyBatch,
  requestOverallSummary,
  unlockLlm,
} from "/static/js/analysis-llm.js";
import {
  engineSettingsCompatible,
  engineSnapshot,
  loadOrMigrateUnifiedWorkspace,
  markCurrentResultSource,
  updateUnifiedWorkspace,
} from "/static/js/analysis-workspace.js";
import {
  buildGameMarkdown,
  collectExportText,
  downloadText,
  exportPgn,
} from "/static/js/analysis-export.js";
import { EngineSupervisor, engineCandidates } from "/static/js/analysis.js";
import {
  ANALYSIS_DEPTH,
} from "/static/js/analysis-config.js";
import {
  completedSearchSummary,
  formatDepthRange,
  searchProvenanceParts,
} from "/static/js/analysis-provenance.js";
import { loadAnalysisSettings } from "/static/js/analysis-settings.js";
import { credentialSecurityAvailable } from "/static/js/analysis-credential.js";
import {
  lineSetsWdlStatus,
  withoutWdl,
} from "/static/js/analysis-wdl.js";
import { renderFactGroups } from "/static/js/analysis-facts.js";
import { readMessages } from "/static/js/ui-messages.js";

const SEARCH_DEPTH = ANALYSIS_DEPTH;
const INITIAL_SETTINGS = loadAnalysisSettings();

function initializeGameAnalysis() {
  const root = document.querySelector("[data-game-root]");
  if (!root) {
    return;
  }
  const SCHEMA_VERSION = Number(root.dataset.schemaVersion || 2);
  const RULES_VERSION = root.dataset.rulesVersion || "";
  const game = JSON.parse(root.dataset.game);
  const startButton = root.querySelector("[data-game-start]");
  const cancelButton = root.querySelector("[data-game-cancel]");
  const continueButton = root.querySelector("[data-game-continue]");
  const restartButton = root.querySelector("[data-game-restart]");
  const status = root.querySelector("[data-game-status]");
  const error = root.querySelector("[data-game-error]");
  const telemetry = document.querySelector("[data-game-telemetry]");
  const depth = document.querySelector("[data-game-depth]");
  const nps = document.querySelector("[data-game-nps]");
  const rootMove = document.querySelector("[data-game-root-move]");
  const empty = document.querySelector("[data-game-empty]");
  const result = document.querySelector("[data-game-result]");
  const board = document.querySelector("[data-game-board]");
  const evaluation = document.querySelector("[data-game-evaluation]");
  const quality = document.querySelector("[data-game-quality]");
  const linesElement = document.querySelector("[data-game-lines]");
  const playback = document.querySelector("[data-game-playback]");
  const playbackStatus = document.querySelector("[data-game-playback-status]");
  const playbackPrev = document.querySelector("[data-game-playback-prev]");
  const playbackNext = document.querySelector("[data-game-playback-next]");
  const playbackReset = document.querySelector("[data-game-playback-reset]");
  const exactElement = document.querySelector("[data-game-exact]");
  const indicatorsElement = document.querySelector("[data-game-indicators]");
  const factsEmpty = document.querySelector("[data-game-facts-empty]");
  const detailSection = document.querySelector("[data-game-detail]");
  const detailBadges = document.querySelector("[data-game-detail-badges]");
  const detailActual = document.querySelector("[data-game-detail-actual]");
  const detailBest = document.querySelector("[data-game-detail-best]");
  const detailPv = document.querySelector("[data-game-detail-pv]");
  const detailLoss = document.querySelector("[data-game-detail-loss]");
  const detailCpl = document.querySelector("[data-game-detail-cpl]");
  const detailTurning = document.querySelector("[data-game-detail-turning]");
  const detailWinBefore = document.querySelector(
    "[data-game-detail-win-before]"
  );
  const detailWinAfter = document.querySelector(
    "[data-game-detail-win-after]"
  );
  const detailEvalBefore = document.querySelector(
    "[data-game-detail-eval-before]"
  );
  const detailEvalAfter = document.querySelector(
    "[data-game-detail-eval-after]"
  );
  const detailMateBefore = document.querySelector(
    "[data-game-detail-mate-before]"
  );
  const detailMateAfter = document.querySelector(
    "[data-game-detail-mate-after]"
  );
  const detailWdlBefore = document.querySelector(
    "[data-game-detail-wdl-before]"
  );
  const detailWdlAfter = document.querySelector(
    "[data-game-detail-wdl-after]"
  );
  const detailEvidence = document.querySelector(
    "[data-game-detail-evidence]"
  );
  const detailReached = document.querySelector(
    "[data-game-detail-reached]"
  );
  const detailTimeCapped = document.querySelector(
    "[data-game-detail-time-capped]"
  );
  const detailTerminal = document.querySelector(
    "[data-game-detail-terminal]"
  );
  const detailExplain = document.querySelector(
    "[data-game-detail-explain]"
  );
  const keyFilter = document.querySelector("[data-game-key-filter]");
  const graph = document.querySelector("[data-game-graph]");
  const moveList = document.querySelector("[data-game-moves]");
  const total = game.positions.length;
  const completed = new Array(total).fill(null);
  const qualityLabels = {
    normal: "",
    inaccuracy: root.dataset.moveClassInaccuracy,
    mistake: root.dataset.moveClassMistake,
    blunder: root.dataset.moveClassBlunder,
  };
  const tagLabels = {
    best: root.dataset.tagBest,
    great: root.dataset.tagGreat,
    miss: root.dataset.tagMiss,
  };
  const turningLabels = {
    non_turning: root.dataset.turningNonTurning,
    light: root.dataset.turningLight,
    significant: root.dataset.turningSignificant,
    decisive: root.dataset.turningDecisive,
    degraded: root.dataset.turningDegraded,
  };
  const evidenceLabels = {
    native: root.dataset.labelNativeWdl,
    estimated: root.dataset.labelEstimatedWdl,
  };
  const evidenceElement = document.querySelector("[data-game-evidence]");
  const provenanceElement = document.querySelector(
    "[data-game-provenance]"
  );

  function assessmentTags(assessment) {
    return (assessment.tags || [])
      .map((tag) => tagLabels[tag] || tag)
      .filter(Boolean);
  }

  function assessmentLabel(assessment) {
    return [
      qualityLabels[assessment.move_class] || "",
      ...assessmentTags(assessment),
    ]
      .filter(Boolean)
      .join(" · ");
  }

  function turningSummary(assessment) {
    if (
      !assessment.turning_level ||
      assessment.turning_level === "non_turning"
    ) {
      return "";
    }
    const label =
      turningLabels[assessment.turning_level] ||
      assessment.turning_level;
    if (assessment.turning_level === "degraded") {
      return assessment.possible_decisive_turn
        ? `${label} · ${labels.possibleDecisive}`
        : "";
    }
    return label;
  }

  function assessmentBadges(assessment) {
    const badges = [];
    const moveClass = qualityLabels[assessment.move_class];
    if (moveClass) {
      badges.push({ text: moveClass, kind: assessment.move_class });
    }
    for (const tag of assessment.tags || []) {
      badges.push({ text: tagLabels[tag] || tag, kind: tag });
    }
    const turning = turningSummary(assessment);
    if (turning) {
      badges.push({
        text: turning,
        kind: `turning-${assessment.turning_level}`,
      });
    }
    if (assessment.is_key) {
      badges.push({ text: labels.key, kind: "key" });
    }
    return badges;
  }

  function appendBadges(target, assessment) {
    if (!target) {
      return;
    }
    target.replaceChildren();
    for (const badge of assessmentBadges(assessment)) {
      const node = document.createElement("span");
      node.className = `analysis-badge analysis-badge-${badge.kind}`;
      node.dataset.gameBadge = badge.kind;
      node.textContent = badge.text;
      target.append(node);
    }
  }

  function renderEvidenceLabel(status) {
    const label = evidenceLabels[status] || "";
    if (evidenceElement) {
      evidenceElement.textContent = label;
      evidenceElement.hidden = !label;
    }
    return Boolean(label);
  }

  function renderGameProvenance(engineMultipv = 3) {
    if (!provenanceElement) {
      return;
    }
    if (!analysis) {
      provenanceElement.textContent = "";
      provenanceElement.hidden = true;
      return;
    }
    const summary = completedSearchSummary(completed);
    const reachedText = formatDepthRange(
      summary.reached_depth_min,
      summary.reached_depth_max,
      uiText.not_available
    );
    const parts = searchProvenanceParts({
      engine: root.dataset.engineVersion || "Stockfish 19",
      resource: analysisSettings.resource,
      runtime: engineRuntime,
      depth: analysis.depth ?? SEARCH_DEPTH,
      engineMultipv: Math.max(3, engineMultipv),
      timeBudget: analysis.time_budget_ms,
      labels: uiText,
    });
    parts.push(`${uiText.reached_depth} ${reachedText}`);
    parts.push(
      `${uiText.time_capped} ${summary.time_capped_count}/` +
        `${summary.position_count}`
    );
    provenanceElement.textContent = parts.join(" · ");
    provenanceElement.hidden = false;
  }

  function renderGameSearchEvidence(status, engineMultipv = 3) {
    if (renderEvidenceLabel(status)) {
      renderGameProvenance(engineMultipv);
      return;
    }
    if (provenanceElement) {
      provenanceElement.textContent = "";
      provenanceElement.hidden = true;
    }
  }

  function formatWdl(wdl) {
    if (!Array.isArray(wdl) || wdl.length !== 3) {
      return labels.notAvailable;
    }
    const percent = (value) => `${(value * 100).toFixed(1)}%`;
    return `W ${percent(wdl[0])} · D ${percent(wdl[1])} · L ${percent(wdl[2])}`;
  }

  function terminalText(terminal) {
    if (!terminal) {
      return labels.none;
    }
    if (terminal.kind === "checkmate") {
      return terminal.winner === "white"
        ? labels.checkmateWhite
        : labels.checkmateBlack;
    }
    if (terminal.kind === "stalemate") {
      return labels.terminalStalemate;
    }
    if (terminal.kind === "insufficient_material") {
      return labels.terminalInsufficient;
    }
    if (terminal.kind === "seventyfive_moves") {
      return labels.terminalSeventyfive;
    }
    return labels.none;
  }
  let analysis = null;
  let runToken = 0;
  let cancelled = false;
  let busy = false;
  let hasStarted = false;
  let activePly = 0;
  let activeCandidateLines = [];
  let selectedLineIndex = null;
  let playbackStep = 0;
  let playbackToken = 0;
  let boardRequest = 0;
  let selectRequest = 0;
  let lastRunInput = null;
  let stale = false;
  let estimatedWdlLocked = false;
  const normalizedLines = new Map();
  let explanationBusy = false;
  const llmText = readMessages("llm-message");
  const uiText = readMessages("ui-message");
  const factText = readMessages("fact-message");
  const failureMessage = (code, fallback) =>
    llmFailureMessage(code, llmText) || fallback;
  const explanations = {};
  let summaryExplanation = null;
  let summaryMeta = null;
  let batchController = null;
  let batchBatches = null;
  let batchBusy = false;
  let pendingBatchIndex = null;
  let lastSummaryProfile = null;
  const usageTotals = { prompt: 0, completion: 0, reasoning: 0, total: 0 };
  window.addEventListener("chessfen:llm-lock", () => {
    explanationStatus.textContent = llmText.locked_timeout;
  });
  const labels = {
    analyzing: root.dataset.statusAnalyzing,
    complete: root.dataset.statusComplete,
    cancelled: root.dataset.statusCancelled,
    stopping: root.dataset.statusStopping,
    ready: root.dataset.statusReady,
    generic: root.dataset.errorGeneric,
    board: root.dataset.errorBoard,
    wdlSourceMismatch: root.dataset.errorWdlSourceMismatch,
    graph: root.dataset.labelGraph,
    key: root.dataset.labelKey,
    none: root.dataset.labelNone,
    notAvailable: "—",
    checkmateWhite: root.dataset.terminalCheckmateWhite,
    checkmateBlack: root.dataset.terminalCheckmateBlack,
    terminalStalemate: root.dataset.terminalStalemate,
    terminalInsufficient: root.dataset.terminalInsufficientMaterial,
    terminalSeventyfive: root.dataset.terminalSeventyfiveMoves,
    mateLoss: root.dataset.labelMateLoss,
    possibleDecisive: root.dataset.labelPossibleDecisive,
    mateWhite: root.dataset.mateWhite,
    mateBlack: root.dataset.mateBlack,
  };
  const boardCache = new Map();
  const workspaceStatus = document.querySelector("[data-workspace-status]");
  const explanationSection = document.querySelector("[data-game-explanation-section]");
  const explanationKeyHint = document.querySelector(
    "[data-game-explanation-key-hint]"
  );
  const explanationOutput = document.querySelector("[data-game-explanation-output]");
  const explanationSummary = document.querySelector("[data-game-explanation-summary]");
  const explanationBestRationale = document.querySelector(
    "[data-game-explanation-best-rationale]"
  );
  const explanationMissed = document.querySelector(
    "[data-game-explanation-missed]"
  );
  const explanationConsequences = document.querySelector(
    "[data-game-explanation-consequences]"
  );
  const explanationAlternatives = document.querySelector("[data-game-explanation-alternatives]");
  const explanationUncertainty = document.querySelector("[data-game-explanation-uncertainty]");
  const explanationStale = document.querySelector("[data-game-explanation-stale]");
  const explanationPassphrase = document.querySelector("[data-game-explanation-passphrase]");
  const explanationStatus = document.querySelector("[data-game-explanation-status]");
  const explanationUsage = document.querySelector("[data-game-explanation-usage]");
  const explanationGenerate = document.querySelector(
    "[data-game-explanation-generate]"
  );
  const staleElement = document.querySelector("[data-game-stale]");
  window.addEventListener("chessfen:game-stale-cleared", () => {
    setStale(false);
  });
  const batchPlan = document.querySelector("[data-game-batch-plan]");
  const batchPreview = document.querySelector("[data-game-batch-preview]");
  const batchGenerate = document.querySelector("[data-game-batch-generate]");
  const batchCancel = document.querySelector("[data-game-batch-cancel]");
  const batchRetry = document.querySelector("[data-game-batch-retry]");
  const batchWarning = document.querySelector("[data-game-batch-warning]");
  const batchStatus = document.querySelector("[data-game-batch-status]");
  const tokenUsage = document.querySelector("[data-game-token-usage]");
  const summarySection = document.querySelector("[data-game-overall-summary]");
  const summaryText = document.querySelector("[data-game-summary-text]");
  const summaryUncertainty = document.querySelector("[data-game-summary-uncertainty]");
  const summaryStale = document.querySelector("[data-game-summary-stale]");
  const summaryRetry = document.querySelector("[data-game-summary-retry]");
  const exportExplanations = document.querySelector(
    "[data-game-export-explanations]"
  );
  const exportPgnButton = document.querySelector("[data-game-export-pgn]");
  const exportMarkdownButton = document.querySelector(
    "[data-game-export-markdown]"
  );
  const exportStatus = document.querySelector("[data-game-export-status]");
  const exportText = collectExportText();
  const workspaceRestore = document.querySelector("[data-workspace-restore]");
  const analysisSettings = {
    multipv: INITIAL_SETTINGS.multipv,
    resource: INITIAL_SETTINGS.resource,
    timeBudget: INITIAL_SETTINGS.timeBudget,
  };
  const runtime = document.querySelector("[data-engine-runtime]");
  const runtimeText = {
    checking: root.dataset.runtimeChecking,
    multithreaded: root.dataset.runtimeMultithreaded,
    single: root.dataset.runtimeSingle,
    mixed: root.dataset.runtimeMixed,
  };
  const engineCandidatesForSettings = engineCandidates(
    analysisSettings.resource
  );
  let engineRuntime = engineCandidatesForSettings[0].runtime;
  let mixedRuntime = false;
  let runtimeFellBack = false;
  function paintRuntime(value, mixed = false) {
    if (!runtime) return;
    const label =
      value === "multithreaded"
        ? runtimeText.multithreaded
        : value === "checking"
          ? runtimeText.checking
          : runtimeText.single;
    runtime.textContent =
      `${label}` +
      (mixed ? ` · ${runtimeText.mixed}` : "") +
      ` · depth ${SEARCH_DEPTH}`;
  }
  function updateGameTelemetry(info) {
    if (info.depth !== null && info.depth !== undefined) {
      depth.textContent = String(info.depth);
    }
    if (info.nps) {
      nps.textContent = String(info.nps);
    }
    if (info.rootMove) {
      rootMove.textContent = info.rootMove;
    }
    telemetry.hidden = false;
  }

  paintRuntime("checking");
  const credentialFeaturesAvailable = credentialSecurityAvailable();
  const engine = new EngineSupervisor(
    engineCandidatesForSettings,
    (info) => {
      if (busy && info.depth !== null) {
        status.textContent =
          `${labels.analyzing} ${completed.filter(Boolean).length + 1}/${total}` +
          ` · depth ${info.depth}`;
        updateGameTelemetry(info);
      }
    },
    {
      onRuntime: ({ runtime: value, mixed, fellBack }) => {
        engineRuntime = value;
        mixedRuntime = mixed;
        runtimeFellBack = runtimeFellBack || fellBack;
        paintRuntime(value, mixed);
        if (mixed) {
          setWorkspaceStatus(root.dataset.runtimeMixedMessage, false);
        } else if (fellBack) {
          setWorkspaceStatus(root.dataset.runtimeFallbackMessage, false);
        }
      },
      settings: {
        multipv: analysisSettings.multipv,
        timeBudget: analysisSettings.timeBudget,
      },
    }
  );

  function setWorkspaceStatus(text, isError = false) {
    if (!workspaceStatus) return;
    workspaceStatus.textContent = text;
    workspaceStatus.hidden = !text;
    workspaceStatus.dataset.error = isError ? "true" : "false";
  }

  function currentGameInput() {
    const form = document.querySelector(".pgn-form");
    return {
      pgn: form?.querySelector("#pgn")?.value || "",
      gameIndex: form?.querySelector("#game_index")?.value || "",
    };
  }

  function setStale(value) {
    stale = Boolean(value);
    if (staleElement) {
      staleElement.hidden = !stale;
    }
    if (explanationGenerate) {
      explanationGenerate.disabled =
        stale || !analysis?.plies[activePly - 1]?.is_key;
    }
    for (const control of [batchPreview, summaryRetry]) {
      if (control) {
        control.disabled = stale;
      }
    }
  }

  function syncStale() {
    const input = currentGameInput();
    setStale(
      Boolean(
        analysis &&
          lastRunInput &&
          (input.pgn !== lastRunInput.pgn ||
            input.gameIndex !== lastRunInput.gameIndex)
      )
    );
  }

  window.addEventListener("chessfen:analysis-settings-changed", (event) => {
    const next = event.detail || {};
    if (
      !Number.isInteger(next.multipv) ||
      !["lite", "full"].includes(next.resource) ||
      !(
        next.timeBudget === null ||
        Number.isInteger(next.timeBudget)
      )
    ) {
      return;
    }
    const candidates = engineCandidates(next.resource);
    const hadRun = Boolean(analysis || hasStarted);
    if (
      !engine.configure({
        candidates,
        settings: {
          multipv: next.multipv,
          timeBudget: next.timeBudget,
        },
      })
    ) {
      return;
    }
    analysisSettings.multipv = next.multipv;
    analysisSettings.resource = next.resource;
    analysisSettings.timeBudget = next.timeBudget;
    engineRuntime = candidates[0].runtime;
    mixedRuntime = false;
    runtimeFellBack = false;
    paintRuntime("checking");
    resetGameView();
    void showBoard(game.start_fen).catch(() => {
      showError(labels.board);
    });
    hasStarted = false;
    lastRunInput = null;
    setBusy(false);
    restartButton.disabled = true;
    setStale(false);
    status.textContent = hadRun
      ? uiText.settings_changed_restart
      : labels.ready;
    if (hadRun) {
      setWorkspaceStatus(uiText.workspace_invalidated, false);
    }
    void updateUnifiedWorkspace((record) => {
      record.current = null;
      record.drafts.game = currentGameInput();
      return record;
    }).then((saved) => {
      if (!saved.ok) {
        setWorkspaceStatus(uiText.workspace_unsaved, true);
        return;
      }
      markCurrentResultSource(null);
      if (workspaceStatus?.dataset.error === "true") {
        setWorkspaceStatus("");
      }
    });
  });

  function gameCurrent(status, result = analysis) {
    const input = lastRunInput || currentGameInput();
    return {
      source: "game",
      input,
      settings: { ...analysisSettings },
      engine: {
        ...engineSnapshot(
          analysisSettings,
          engineRuntime,
          mixedRuntime,
          runtimeFellBack,
        ),
        completed,
        wdlFallback: estimatedWdlLocked,
      },
      presentation: {
        language: document.documentElement.lang,
        audience: "club",
      },
      status,
      result,
      gameData: game,
      explanations,
      summaryExplanation,
      summaryMeta,
      usageTotals,
    };
  }

  async function persistGame(status, result = analysis) {
    const current = gameCurrent(status, result);
    const draft = currentGameInput();
    const saved = await updateUnifiedWorkspace((record) => {
      record.drafts.game = draft;
      record.current = current;
      return record;
    });
    if (!saved.ok) {
      setWorkspaceStatus(
        uiText.workspace_unsaved,
        true
      );
    } else {
      markCurrentResultSource("game");
      if (workspaceStatus?.dataset.error === "true") {
        setWorkspaceStatus("");
      }
    }
  }

  function setBusy(value) {
    busy = value;
    startButton.disabled = value;
    cancelButton.disabled = !value;
    continueButton.disabled =
      value || !hasStarted || completed.every(Boolean);
    restartButton.disabled = value;
    for (const control of document.querySelectorAll(
      "[data-analysis-settings] select"
    )) {
      control.disabled = value;
    }
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  async function postJson(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload?.error?.code || "network");
    }
    return payload;
  }

  async function showBoard(fen) {
    const token = ++boardRequest;
    if (boardCache.has(fen)) {
      board.src = boardCache.get(fen);
      return;
    }
    const position = await postJson(root.dataset.positionEndpoint, { fen });
    if (token !== boardRequest) {
      return;
    }
    boardCache.set(fen, position.board_uri);
    board.src = position.board_uri;
  }

  function renderGameExplanation(ply) {
    if (!credentialFeaturesAvailable) {
      explanationSection.hidden = true;
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      explanationUsage.textContent = "";
      return;
    }
    if (!analysis) {
      explanationSection.hidden = true;
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      explanationUsage.textContent = "";
      return;
    }
    explanationSection.hidden = false;
    const data = ply > 0 ? analysis.plies[ply - 1] : null;
    const keyAllowed = Boolean(data?.is_key);
    explanationGenerate.disabled = stale || !keyAllowed;
    if (explanationKeyHint) {
      explanationKeyHint.hidden = !data || keyAllowed;
    }
    if (!keyAllowed) {
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      explanationUsage.textContent = "";
      return;
    }
    const stored = explanations[ply];
    if (!stored) {
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      explanationUsage.textContent = "";
      return;
    }
    const profile = loadLlmProfile();
    const target = currentGameTarget(ply);
    const cache = explanationCacheState(
      target ? singleGameExplanationPayload(target) : null,
      profile,
      stored.meta
    );
    explanationStale.hidden = cache.valid;
    explanationOutput.hidden = !cache.valid;
    explanationUsage.textContent = usageText(stored.usage);
    if (!cache.valid) {
      return;
    }
    const shown = finalizeGameExplanation(
      stored.explanation,
      target
    );
    explanationSummary.textContent = shown.summary;
    explanationBestRationale.textContent =
      shown.best_move_rationale;
    explanationMissed.textContent =
      shown.missed_opportunities;
    explanationConsequences.textContent = shown.consequences;
    explanationAlternatives.textContent =
      shown.alternatives || "—";
    explanationUncertainty.textContent = shown.uncertainty;
  }

  function evaluationLabel(evaluation) {
    if (evaluation.kind !== "mate" || evaluation.value === 0) {
      return evaluation.text;
    }
    return (
      `${evaluation.text} · ` +
      (evaluation.value > 0 ? labels.mateWhite : labels.mateBlack)
    );
  }

  async function renderPlaybackStep() {
    if (selectedLineIndex === null) {
      return;
    }
    const line = activeCandidateLines[selectedLineIndex];
    if (!line) {
      return;
    }
    const token = (playbackToken += 1);
    const fen =
      playbackStep === 0
        ? game.positions[activePly - 1]
        : line.moves[playbackStep - 1].fen;
    await showBoard(fen);
    if (token !== playbackToken) {
      return;
    }
    evaluation.textContent = evaluationLabel(line.evaluation);
    quality.textContent = "";
    playbackStatus.textContent =
      `#${line.rank} · ${playbackStep}/${line.moves.length}`;
    playbackPrev.disabled = playbackStep === 0;
    playbackNext.disabled = playbackStep >= line.moves.length;
  }

  async function startCandidatePlayback(index) {
    if (!activeCandidateLines[index] || activePly <= 0) {
      return;
    }
    selectedLineIndex = index;
    playbackStep = 0;
    playback.hidden = false;
    for (const item of linesElement.querySelectorAll("[data-line-index]")) {
      item.setAttribute(
        "aria-pressed",
        item.dataset.lineIndex === String(index) ? "true" : "false"
      );
    }
    await renderPlaybackStep();
  }

  function renderPlyDetail(data, normalizedLines) {
    const assessment = data.assessment;
    detailSection.hidden = false;
    if (factsEmpty) {
      factsEmpty.hidden = true;
    }
    appendBadges(detailBadges, assessment);
    detailActual.textContent =
      `${assessment.actual_move.san} (${assessment.actual_move.uci})`;
    detailBest.textContent =
      `${assessment.best_move.san} (${assessment.best_move.uci})`;
    detailPv.textContent =
      normalizedLines[0]?.moves.map((move) => move.san).join(" ") ||
      labels.notAvailable;
    detailLoss.textContent = `${Number(assessment.loss_pct).toFixed(1)}%`;
    detailCpl.textContent = assessment.mate_loss
      ? labels.mateLoss
      : assessment.cpl === null
        ? labels.notAvailable
        : String(assessment.cpl);
    const turning =
      turningLabels[assessment.turning_level] ||
      assessment.turning_level;
    detailTurning.textContent =
      assessment.turning_score === null
        ? turning
        : `${turning} · ${Number(
            assessment.turning_score
          ).toFixed(3)}`;
    detailWinBefore.textContent =
      `${(assessment.win_before_S * 100).toFixed(1)}%`;
    detailWinAfter.textContent =
      `${(assessment.win_after_S * 100).toFixed(1)}%`;
    detailEvalBefore.textContent = evaluationLabel(
      data.evaluation_before
    );
    detailEvalAfter.textContent = evaluationLabel(
      data.evaluation_after
    );
    detailMateBefore.textContent =
      assessment.mate_before_S === null ||
      assessment.mate_before_S === undefined
        ? labels.notAvailable
        : `M${assessment.mate_before_S}`;
    detailMateAfter.textContent =
      assessment.mate_after_S === null ||
      assessment.mate_after_S === undefined
        ? labels.notAvailable
        : `M${assessment.mate_after_S}`;
    detailWdlBefore.textContent = formatWdl(assessment.wdl_before_S);
    detailWdlAfter.textContent = formatWdl(assessment.wdl_after_S);
    detailEvidence.textContent =
      evidenceLabels[assessment.metadata?.wdl_status] ||
      labels.notAvailable;
    detailReached.textContent = Number.isInteger(
      assessment.metadata?.reached_depth
    )
      ? String(assessment.metadata.reached_depth)
      : labels.notAvailable;
    const timeCapped = assessment.metadata?.time_capped;
    detailTimeCapped.textContent =
      typeof timeCapped === "boolean"
        ? timeCapped
          ? uiText.yes
          : uiText.no
        : labels.notAvailable;
    detailTerminal.textContent = terminalText(assessment.terminal);
    detailExplain.hidden =
      !assessment.is_key || !credentialFeaturesAvailable;
    detailExplain.disabled =
      !assessment.is_key || stale;
    renderFactGroups(
      exactElement,
      indicatorsElement,
      data.exact_facts,
      data.indicators,
      factText
    );
  }

  async function selectPly(ply) {
    const token = (selectRequest += 1);
    activePly = ply;
    activeCandidateLines = [];
    selectedLineIndex = null;
    playbackStep = 0;
    playbackToken += 1;
    playback.hidden = true;
    playbackStatus.textContent = "";
    renderGameExplanation(ply);
    const index = Math.max(0, ply);
    await showBoard(game.positions[index]);
    if (token !== selectRequest) {
      return;
    }
    evaluation.textContent = evaluationLabel(analysis.evaluations[index]);
    quality.textContent = "";
    linesElement.replaceChildren();
    if (detailSection) {
      detailSection.hidden = ply <= 0;
    }
    if (factsEmpty) {
      factsEmpty.hidden = ply > 0;
    }
    if (ply > 0) {
      const data = analysis.plies[ply - 1];
      quality.textContent = assessmentLabel(data.assessment);
      const normalized = await postJson(root.dataset.linesEndpoint, {
        fen: game.positions[index - 1],
        lines: completed[index - 1].lines,
      });
      if (token !== selectRequest) {
        return;
      }
      const normalizedCandidates = normalized.lines;
      normalizedLines.set(ply, normalizedCandidates);
      activeCandidateLines = normalizedCandidates.slice(
        0,
        analysisSettings.multipv
      );
      activeCandidateLines.forEach((line, lineIndex) => {
        const item = document.createElement("li");
        item.className = "candidate-line";
        const select = document.createElement("button");
        select.type = "button";
        select.className = "candidate-line-select";
        select.dataset.lineIndex = String(lineIndex);
        select.setAttribute("aria-pressed", "false");
        const moves = document.createElement("p");
        moves.className = "candidate-line-moves";
        moves.textContent =
          `#${line.rank} ${line.evaluation.text} · ` +
          line.moves.map((move) => move.san).join(" ");
        select.append(moves);
        item.append(select);
        linesElement.append(item);
      });
      renderPlyDetail(data, normalizedCandidates);
      renderGameExplanation(ply);
    }
    for (const button of moveList.querySelectorAll("[data-ply]")) {
      button.setAttribute(
        "aria-current",
        button.dataset.ply === String(ply) ? "true" : "false"
      );
    }
  }

  function lineIndexFromTarget(target) {
    if (!(target instanceof Element)) {
      return null;
    }
    const item = target.closest("[data-line-index]");
    return item ? Number.parseInt(item.dataset.lineIndex, 10) : null;
  }

  linesElement.addEventListener("click", (event) => {
    const index = lineIndexFromTarget(event.target);
    if (index !== null) {
      void startCandidatePlayback(index);
    }
  });
  playbackPrev?.addEventListener("click", () => {
    if (playbackStep === 0) return;
    playbackStep -= 1;
    void renderPlaybackStep();
  });
  playbackNext?.addEventListener("click", () => {
    const line = activeCandidateLines[selectedLineIndex];
    if (!line || playbackStep >= line.moves.length) return;
    playbackStep += 1;
    void renderPlaybackStep();
  });
  playbackReset?.addEventListener("click", () => {
    if (activePly > 0) {
      void selectPly(activePly);
    }
  });

  function renderGraph() {
    const ns = "http://www.w3.org/2000/svg";
    const width = 800;
    const height = 120;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "group");
    svg.setAttribute("aria-label", labels.graph);
    const points = analysis.evaluations.map((item, index) => {
      const value =
        item.kind === "mate"
          ? (item.value > 0 ? 800 : -800)
          : Math.max(-800, Math.min(800, item.value));
      return [
        (index / Math.max(1, total - 1)) * width,
        height / 2 - (value / 800) * (height / 2 - 8),
      ];
    });
    const zero = document.createElementNS(ns, "line");
    zero.setAttribute("x1", "0");
    zero.setAttribute("y1", String(height / 2));
    zero.setAttribute("x2", String(width));
    zero.setAttribute("y2", String(height / 2));
    zero.setAttribute("class", "analysis-graph-zero");
    svg.append(zero);
    const polyline = document.createElementNS(ns, "polyline");
    polyline.setAttribute(
      "points",
      points.map((point) => point.join(",")).join(" ")
    );
    polyline.setAttribute("class", "analysis-graph-line");
    svg.append(polyline);
    const step = width / Math.max(1, total);
    points.forEach((point, index) => {
      const hit = document.createElementNS(ns, "rect");
      hit.setAttribute("x", String(Math.max(0, point[0] - step / 2)));
      hit.setAttribute("y", "0");
      hit.setAttribute("width", String(step));
      hit.setAttribute("height", String(height));
      hit.setAttribute("fill", "transparent");
      hit.setAttribute("data-graph-ply", String(index));
      hit.setAttribute("tabindex", "0");
      hit.setAttribute("role", "button");
      hit.setAttribute("aria-label", `${labels.graph} ${index}`);
      svg.append(hit);
    });
    graph.replaceChildren(svg);
  }

  function renderMoveList() {
    moveList.replaceChildren();
    const initial = document.createElement("button");
    initial.type = "button";
    initial.className = "pgn-move-button";
    initial.dataset.ply = "0";
    initial.textContent = "0";
    moveList.append(initial);
    const onlyKey = Boolean(keyFilter?.checked);
    for (const ply of analysis.plies) {
      if (onlyKey && !ply.is_key) {
        continue;
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "pgn-move-button";
      button.dataset.ply = String(ply.ply);
      button.dataset.key = ply.is_key ? "true" : "false";
      button.setAttribute(
        "aria-current",
        ply.ply === activePly ? "true" : "false"
      );
      const move = document.createElement("span");
      move.className = "pgn-move-san";
      move.textContent =
        `${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san}`;
      const evaluation = document.createElement("span");
      evaluation.className = "pgn-move-evaluation";
      evaluation.textContent = ply.evaluation_after.text;
      const badges = document.createElement("span");
      badges.className = "analysis-badges pgn-move-badges";
      appendBadges(badges, ply.assessment);
      button.append(move, badges, evaluation);
      moveList.append(button);
    }
  }

  function usageText(usage) {
    if (!usage) return "";
    return uiText.token_usage
      .replace("{prompt}", String(usage.prompt))
      .replace("{completion}", String(usage.completion))
      .replace("{reasoning}", String(usage.reasoning))
      .replace("{total}", String(usage.total));
  }

  function renderUsage() {
    const used = Object.values(usageTotals).some((value) => value > 0);
    tokenUsage.textContent = used ? usageText(usageTotals) : "";
  }

  function exportProvenance() {
    const storedMeta =
      Object.values(explanations)[0]?.meta || summaryMeta || null;
    const profile = loadLlmProfile();
    const summary = completedSearchSummary(completed);
    return {
      white: exportText.white,
      black: exportText.black,
      engine: root.dataset.engineVersion || "Stockfish 19",
      depth: analysis?.depth ?? SEARCH_DEPTH,
      engine_multipv:
        analysis?.engine_multipv ??
        Math.max(3, analysisSettings.multipv),
      display_lines: analysisSettings.multipv,
      time_budget_ms: analysis?.time_budget_ms,
      reached_depth_min: summary.reached_depth_min,
      reached_depth_max: summary.reached_depth_max,
      time_capped_count: summary.time_capped_count,
      schema_version: analysis?.schema_version ?? null,
      rules_version: analysis?.rules_version || null,
      wdl_status: analysis?.wdl_status || null,
      resource: analysisSettings.resource,
      provider:
        storedMeta?.provider || profile?.provider || exportText.not_available,
      model: storedMeta?.model || profile?.model || exportText.not_available,
    };
  }

  async function validGameExplanations() {
    const profile = loadLlmProfile();
    const valid = {};
    if (!profile || !analysis) {
      return valid;
    }
    let targets;
    try {
      targets = await gameTargets();
    } catch (error) {
      return valid;
    }
    for (const target of targets) {
      const stored = explanations[target.ply];
      if (!stored) {
        continue;
      }
      const cache = explanationCacheState(
        singleGameExplanationPayload(target),
        profile,
        stored.meta
      );
      if (cache.valid) {
        valid[target.ply] = {
          ...stored,
          explanation: finalizeGameExplanation(
            stored.explanation,
            target
          ),
        };
      }
    }
    return valid;
  }

  function validGameSummary() {
    const profile = loadLlmProfile();
    if (!summaryExplanation || !profile || !summaryMeta) {
      return null;
    }
    return profile.language === summaryMeta.language &&
      profile.audience === summaryMeta.audience
      ? summaryExplanation
      : null;
  }

  function exportAnnotations(includeExplanations, validExplanations = {}) {
    return (analysis?.plies || []).map((ply) => {
      const explanation =
        includeExplanations
          ? validExplanations[ply.ply]?.explanation || null
          : null;
      return {
        ply: ply.ply,
        move_class: ply.assessment.move_class,
        tags: ply.assessment.tags,
        score_kind: ply.evaluation_after.kind,
        score_value: ply.evaluation_after.value,
        cpl: ply.assessment.cpl,
        loss_pct: ply.assessment.loss_pct,
        turning_level: ply.assessment.turning_level,
        mate_loss: ply.assessment.mate_loss,
        explanation,
      };
    });
  }

  async function handleGamePgnExport() {
    if (!analysis) return;
    const form = document.querySelector(".pgn-form");
    const selectedPgn = game.pgn || "";
    const fallbackPgn = form?.querySelector("#pgn")?.value || "";
    const fallbackIndex = Number.parseInt(
      form?.querySelector("#game_index")?.value || "0",
      10
    );
    try {
      const includeExplanations = exportExplanations.checked;
      const validExplanations = includeExplanations
        ? await validGameExplanations()
        : {};
      const provenance = exportProvenance();
      await exportPgn(root.dataset.exportPgnEndpoint, {
        pgn: selectedPgn || fallbackPgn,
        game_index: selectedPgn ? 0 : fallbackIndex,
        include_explanations: includeExplanations,
        schema_version: analysis.schema_version,
        rules_version: analysis.rules_version,
        wdl_status: analysis.wdl_status,
        engine_version: provenance.engine,
        depth: provenance.depth,
        engine_multipv: provenance.engine_multipv,
        display_lines: provenance.display_lines,
        time_budget_ms: provenance.time_budget_ms,
        reached_depth_min: provenance.reached_depth_min,
        reached_depth_max: provenance.reached_depth_max,
        time_capped_count: provenance.time_capped_count,
        annotations: exportAnnotations(
          includeExplanations,
          validExplanations
        ),
      });
      exportStatus.textContent = exportText.export_ready;
    } catch (error) {
      exportStatus.textContent = exportText.export_failed;
    }
  }

  async function handleGameMarkdownExport() {
    if (!analysis) return;
    try {
      await ensureGameLines();
    } catch (error) {
      exportStatus.textContent = exportText.export_failed;
      return;
    }
    const includeExplanations = exportExplanations.checked;
    const validExplanations = includeExplanations
      ? await validGameExplanations()
      : {};
    const form = document.querySelector(".pgn-form");
    const inputPgn =
      game.pgn || form?.querySelector("#pgn")?.value || "";
    const exportLines = analysis.plies.map((ply) => ({
      lines: normalizedLines.get(ply.ply) || [],
    }));
    const provenance = exportProvenance();
    const markdown = buildGameMarkdown({
      text: exportText,
      assessmentLabels: {
        ...qualityLabels,
        ...turningLabels,
        normal: root.dataset.labelNormalClass,
        ...tagLabels,
        key: labels.key,
      },
      game,
      inputPgn,
      analysis,
      completed: exportLines,
      explanations: validExplanations,
      summaryExplanation: includeExplanations
        ? validGameSummary()
        : null,
      includeExplanations,
      provenance,
    });
    downloadText(
      "chessfen-game-analysis.md",
      markdown,
      "text/markdown;charset=utf-8"
    );
    exportStatus.textContent = exportText.export_ready;
  }

  exportPgnButton?.addEventListener("click", handleGamePgnExport);
  exportMarkdownButton?.addEventListener(
    "click",
    handleGameMarkdownExport
  );

  function renderSummary() {
    if (!summaryExplanation) {
      summarySection.hidden = true;
      return;
    }
    summarySection.hidden = false;
    summaryText.textContent = summaryExplanation.summary;
    summaryUncertainty.textContent = summaryExplanation.uncertainty;
    const profile = loadLlmProfile();
    summaryStale.hidden =
      !profile ||
      !summaryMeta ||
      (profile.language === summaryMeta.language &&
        profile.audience === summaryMeta.audience);
  }

  async function ensureGameLines() {
    if (!analysis) return;
    for (const ply of analysis.plies) {
      if (normalizedLines.has(ply.ply)) continue;
      const rawLines = completed[ply.ply - 1]?.lines || [];
      if (!rawLines.length) continue;
      const normalized = await postJson(root.dataset.linesEndpoint, {
        fen: game.positions[ply.ply - 1],
        lines: rawLines,
      });
      normalizedLines.set(ply.ply, normalized.lines);
    }
  }

  function buildGameTarget(ply, candidateLines) {
    return {
      ply: ply.ply,
      move: `${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san}`,
      move_class: ply.assessment.move_class,
      tags: ply.assessment.tags,
      depth_limit: ply.assessment.metadata?.depth ?? null,
      time_budget_ms: ply.assessment.metadata?.time_budget_ms,
      reached_depth:
        ply.assessment.metadata?.reached_depth ?? null,
      time_capped:
        typeof ply.assessment.metadata?.time_capped === "boolean"
          ? ply.assessment.metadata.time_capped
          : null,
      loss_pct: ply.assessment.loss_pct,
      win_before_S: ply.assessment.win_before_S,
      win_after_S: ply.assessment.win_after_S,
      wdl_before_S: ply.assessment.wdl_before_S,
      wdl_after_S: ply.assessment.wdl_after_S,
      cpl: ply.assessment.cpl,
      mate_loss: ply.assessment.mate_loss,
      mate_before_S: ply.assessment.mate_before_S,
      mate_after_S: ply.assessment.mate_after_S,
      turning_level: ply.assessment.turning_level,
      turning_score: ply.assessment.turning_score,
      possible_decisive_turn:
        ply.assessment.possible_decisive_turn,
      key_reasons: ply.key_reasons,
      actual_move: ply.assessment.actual_move,
      best_move: ply.assessment.best_move,
      terminal: ply.assessment.terminal,
      exact_facts: ply.exact_facts,
      indicators: ply.indicators,
      evaluation_before: ply.evaluation_before,
      evaluation_after: ply.evaluation_after,
      candidate_lines: (candidateLines || []).slice(
        0,
        analysisSettings.multipv
      ),
      neighbors: analysis.plies
        .filter((item) => Math.abs(item.ply - ply.ply) === 1)
        .map((item) => ({
          ply: item.ply,
          san: item.san,
          move_class: item.assessment.move_class,
        })),
    };
  }

  function gameProvenance() {
    const summary = completedSearchSummary(completed);
    return {
      schema_version: analysis.schema_version,
      rules_version: analysis.rules_version,
      wdl_status: analysis.wdl_status,
      reached_depth_min: summary.reached_depth_min,
      reached_depth_max: summary.reached_depth_max,
      time_capped_count: summary.time_capped_count,
      engine: {
        name: "Stockfish",
        version: root.dataset.engineVersion || "Stockfish 19",
        resource: analysisSettings.resource,
        runtime: engineRuntime,
        depth: analysis.depth,
        engine_multipv: analysis.engine_multipv,
        display_multipv: analysisSettings.multipv,
        time_budget_ms: analysis.time_budget_ms,
      },
    };
  }

  function gameGrounding() {
    return {
      white: game.white,
      black: game.black,
      result: game.result,
      mainline: compactGame(),
    };
  }

  function singleGameExplanationPayload(target) {
    return {
      source: "game",
      provenance: gameProvenance(),
      game: gameGrounding(),
      target,
    };
  }

  function finalizeGameExplanation(explanation, target) {
    return finalizeNoOmission(
      explanation,
      target?.actual_move?.uci,
      target?.best_move?.uci,
      uiText.no_engine_omission
    );
  }

  function currentGameTarget(ply) {
    if (!analysis || ply <= 0) {
      return null;
    }
    const data = analysis.plies[ply - 1];
    const candidateLines = (
      normalizedLines.get(ply) || activeCandidateLines || []
    ).slice(0, analysisSettings.multipv);
    return buildGameTarget(data, candidateLines);
  }

  async function gameTargets() {
    const current = analysis;
    const targets = [];
    if (!current) {
      return targets;
    }
    for (const ply of current.plies.filter((item) => item.is_key)) {
      let candidateLines = normalizedLines.get(ply.ply);
      const rawLines = completed[ply.ply - 1]?.lines || [];
      if (!candidateLines && rawLines.length) {
        const normalized = await postJson(root.dataset.linesEndpoint, {
          fen: game.positions[ply.ply - 1],
          lines: rawLines,
        });
        candidateLines = normalized.lines;
        normalizedLines.set(ply.ply, candidateLines);
      }
      targets.push(buildGameTarget(ply, candidateLines));
    }
    return targets;
  }

  function compactGame() {
    return analysis.plies
      .map((ply) => {
        const label = assessmentLabel(ply.assessment);
        return (
          `${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san}` +
          ` (${label || "normal"}${ply.is_key ? ", key" : ""})`
        );
      })
      .join(" ");
  }

  async function prepareBatch() {
    if (batchBusy) return;
    if (stale) {
      batchStatus.textContent = staleElement?.textContent || "";
      return;
    }
    let targets;
    try {
      targets = await gameTargets();
    } catch (error) {
      batchStatus.textContent = uiText.batch_prepare_failed;
      return;
    }
    if (!targets.length) {
      batchStatus.textContent = uiText.no_key_plies;
      return;
    }
    batchBatches = [];
    for (let index = 0; index < targets.length; index += 5) {
      batchBatches.push(targets.slice(index, index + 5));
    }
    pendingBatchIndex = null;
    batchPlan.textContent = uiText.batch_plan
      .replace("{keyPlies}", String(targets.length))
      .replace("{batches}", String(batchBatches.length));
    batchGenerate.hidden = false;
    batchRetry.hidden = true;
    batchStatus.textContent = uiText.review_batch_plan;
  }

  async function ensureLlmReady() {
    const profile = loadLlmProfile();
    if (!profile) {
      explanationStatus.textContent = llmText.configure_profile;
      return null;
    }
    if (!profileRequestReady(profile)) {
      explanationStatus.textContent = llmText.confirm_request;
      return null;
    }
    if (!llmUnlocked()) {
      const unlocked = await unlockLlm(explanationPassphrase.value, profile);
      if (!unlocked.ok) {
        explanationStatus.textContent = llmText.unlock_failed;
        return null;
      }
    }
    return profile;
  }

  function addUsage(usage) {
    if (!usage) return;
    for (const key of ["prompt", "completion", "reasoning", "total"]) {
      usageTotals[key] += usage[key] || 0;
    }
    renderUsage();
  }

  async function generateBatches(profile, startIndex = 0) {
    if (batchBusy || !batchBatches) return;
    if (stale) {
      batchStatus.textContent = staleElement?.textContent || "";
      return;
    }
    batchBusy = true;
    batchPreview.disabled = true;
    batchController = new AbortController();
    batchGenerate.hidden = true;
    batchCancel.hidden = false;
    batchRetry.hidden = true;
    batchWarning.hidden = false;
    const meta = {
      language: profile.language,
      audience: profile.audience,
      provider: profile.provider,
      model: profile.model,
    };
    try {
      for (let index = startIndex; index < batchBatches.length; index += 1) {
        batchStatus.textContent = uiText.generating_batch
          .replace("{current}", String(index + 1))
          .replace("{total}", String(batchBatches.length));
        const result = await requestKeyPlyBatch(
          profile,
          {
            source: "game",
            provenance: gameProvenance(),
            game: gameGrounding(),
            targets: batchBatches[index],
          },
          batchController.signal
        );
        if (!result.ok) {
          if (result.code === "cancelled") {
            batchStatus.textContent = uiText.batch_cancelled;
            return;
          }
          pendingBatchIndex = index;
          batchRetry.hidden = false;
          batchStatus.textContent = failureMessage(
            result.code,
            result.code === "budget_exhausted"
              ? uiText.generation_budget_exhausted
              : uiText.batch_failed.replace("{code}", result.code)
          );
          return;
        }
        for (const [ply, explanation] of Object.entries(result.explanations)) {
          const target = batchBatches[index].find(
            (item) => item.ply === Number(ply)
          );
          explanations[Number(ply)] = {
            explanation,
            meta: {
              ...meta,
              fingerprint: target
                ? explanationFingerprint(
                    singleGameExplanationPayload(target),
                    profile
                  )
                : null,
            },
          };
        }
        addUsage(result.usage);
        await persistGame(analysis ? "complete" : "incomplete", analysis);
        renderGameExplanation(activePly);
        batchStatus.textContent = uiText.completed_batch
          .replace("{current}", String(index + 1))
          .replace("{total}", String(batchBatches.length));
      }
      batchStatus.textContent = uiText.overall_summary_generating;
      lastSummaryProfile = profile;
      const summary = await requestOverallSummary(
        profile,
        {
          game: { white: game.white, black: game.black, result: game.result, mainline: compactGame() },
          key_plies: analysis.key_plies,
        },
        batchController.signal
      );
      if (!summary.ok) {
        summarySection.hidden = false;
        summaryRetry.hidden = false;
        batchStatus.textContent = failureMessage(
          summary.code,
          summary.code === "cancelled"
            ? uiText.batch_cancelled
            : uiText.summary_failed_after_batches
        );
        return;
      }
      summaryExplanation = summary.summary;
      summaryMeta = meta;
      summaryRetry.hidden = true;
      addUsage(summary.usage);
      renderSummary();
      await persistGame(analysis ? "complete" : "incomplete", analysis);
      batchStatus.textContent = uiText.key_ply_summary_complete;
    } finally {
      batchBusy = false;
      batchPreview.disabled = false;
      batchController = null;
      batchCancel.hidden = true;
      batchWarning.hidden = true;
    }
  }

  async function renderGameAnalysis(payload, restored = false) {
    analysis = payload;
    empty.hidden = true;
    result.hidden = false;
    renderGraph();
    renderMoveList();
    await selectPly(0);
    explanationSection.hidden = !credentialFeaturesAvailable;
    renderSummary();
    renderUsage();
    renderGameSearchEvidence(
      payload.wdl_status,
      payload.engine_multipv
    );
    status.textContent = restored
      ? uiText.workspace_restored
      : labels.complete;
    syncStale();
  }

  function gameWdlStatus() {
    return lineSetsWdlStatus(
      completed
        .filter((entry) => entry && entry.lines.length)
        .map((entry) => entry.lines)
    );
  }

  function stripCompletedWdl() {
    for (const entry of completed) {
      if (entry?.lines) {
        entry.lines = withoutWdl(entry.lines);
      }
    }
  }

  function lockEstimatedWdl() {
    estimatedWdlLocked = true;
    stripCompletedWdl();
    setWorkspaceStatus(uiText.estimated_wdl_fallback, false);
  }

  async function finish() {
    const wdlStatus = estimatedWdlLocked
      ? "estimated"
      : gameWdlStatus();
    if (wdlStatus === "estimated") {
      lockEstimatedWdl();
    }
    const payload = await postJson(root.dataset.resultsEndpoint, {
      start_fen: game.start_fen,
      moves: game.moves.map((move) => move.uci),
      time_budget_ms: analysisSettings.timeBudget,
      positions: completed.map((entry) => ({
        lines: entry.lines,
      })),
    });
    if (payload.wdl_status === "estimated") {
      lockEstimatedWdl();
    }
    await persistGame("complete", payload);
    await renderGameAnalysis(payload);
  }

  function resetGameView() {
    completed.fill(null);
    analysis = null;
    activePly = 0;
    activeCandidateLines = [];
    selectedLineIndex = null;
    playbackStep = 0;
    playbackToken += 1;
    normalizedLines.clear();
    clearDependentResults();
    telemetry.hidden = true;
    depth.textContent = "";
    nps.textContent = "";
    rootMove.textContent = "";
    evaluation.textContent = "";
    quality.textContent = "";
    detailSection.hidden = true;
    playback.hidden = true;
    playbackStatus.textContent = "";
    result.hidden = true;
    empty.hidden = false;
    linesElement.replaceChildren();
    graph.replaceChildren();
    moveList.replaceChildren();
  }

  function clearDependentResults() {
    renderGameSearchEvidence(null);
    for (const key of Object.keys(explanations)) {
      delete explanations[key];
    }
    summaryExplanation = null;
    summaryMeta = null;
    lastSummaryProfile = null;
    pendingBatchIndex = null;
    batchBatches = null;
    for (const key of Object.keys(usageTotals)) {
      usageTotals[key] = 0;
    }
    explanationUsage.textContent = "";
    explanationOutput.hidden = true;
    explanationStale.hidden = true;
    normalizedLines.clear();
    summarySection.hidden = true;
    summaryRetry.hidden = true;
    batchPlan.textContent = "";
    batchGenerate.hidden = true;
    batchRetry.hidden = true;
    batchCancel.hidden = true;
    batchWarning.hidden = true;
    batchStatus.textContent = "";
    renderUsage();
  }

  async function runQueue(reset) {
    if (reset) {
      estimatedWdlLocked = false;
    }
    hasStarted = true;
    lastRunInput = openedGameInput;
    setStale(false);
    if (reset) {
      resetGameView();
    }
    if (reset) {
      await persistGame("incomplete", null);
    }
    const token = (runToken += 1);
    cancelled = false;
    setBusy(true);
    error.hidden = true;
    try {
      for (let index = 0; index < total; index += 1) {
        if (completed[index]) {
          continue;
        }
        if (token !== runToken || cancelled) {
          return;
        }
        if (game.terminal_positions[index]) {
          completed[index] = { lines: [] };
          continue;
        }
        status.textContent = uiText.analyzing_position
          .replace("{current}", String(index + 1))
          .replace("{total}", String(total));
        const result = await engine.analyze(game.positions[index]);
        if (token !== runToken) {
          return;
        }
        updateGameTelemetry(result);
        if (result.cancelled || cancelled) {
          status.textContent = labels.cancelled;
          return;
        }
        // Persisted for Game-level search provenance and the benchmark seam.
        completed[index] = {
          lines: result.lines,
          reachedDepth: result.depth,
          timeCapped: result.timeCapped,
        };
        await persistGame("incomplete", analysis);
      }
      await finish();
    } catch (exception) {
      showError(
        exception?.message === "wdl_source_mismatch"
          ? labels.wdlSourceMismatch
          : labels.generic
      );
      status.textContent = uiText.analysis_stopped;
    } finally {
      if (token === runToken) {
        setBusy(false);
      }
    }
  }

  startButton.addEventListener("click", () => {
    if (batchBusy) return;
    if (hasStarted && !window.confirm(uiText.restart_game_confirm)) {
      return;
    }
    void runQueue(true);
  });
  continueButton.addEventListener("click", () => {
    if (batchBusy) return;
    void runQueue(false);
  });
  restartButton.addEventListener("click", async () => {
    if (!window.confirm(uiText.restart_game_confirm)) {
      return;
    }
    batchController?.abort();
    completed.fill(null);
    analysis = null;
    await persistGame("incomplete", null);
    await runQueue(true);
  });
  cancelButton.addEventListener("click", async () => {
    cancelled = true;
    status.textContent = labels.stopping;
    if (engine.busy) {
      try {
        await engine.cancel();
      } catch (exception) {
        showError(uiText.engine_stop_failed);
      }
    }
  });

  function plyFromTarget(target) {
    if (!(target instanceof Element)) {
      return null;
    }
    const node = target.closest("[data-ply], [data-graph-ply]");
    if (!node) {
      return null;
    }
    return Number.parseInt(
      node.dataset.ply ?? node.dataset.graphPly ?? "",
      10
    );
  }

  for (const container of [moveList, graph]) {
    container.addEventListener("click", (event) => {
      const ply = plyFromTarget(event.target);
      if (ply !== null && analysis) {
        selectPly(ply);
      }
    });
    container.addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && analysis) {
        const ply = plyFromTarget(event.target);
        if (ply !== null) {
          event.preventDefault();
          selectPly(ply);
        }
      }
    });
  }

  keyFilter?.addEventListener("change", () => {
    if (!analysis) {
      return;
    }
    renderMoveList();
    if (
      keyFilter.checked &&
      activePly > 0 &&
      !analysis.plies[activePly - 1]?.is_key
    ) {
      void selectPly(analysis.key_plies[0] || 0);
    }
  });

  const pgnForm = document.querySelector(".pgn-form");
  const openedGameInput = {
    pgn: pgnForm?.querySelector("#pgn")?.value || game.pgn || "",
    gameIndex:
      pgnForm?.querySelector("#game_index")?.value || "",
  };
  for (const input of [
    pgnForm?.querySelector("#pgn"),
    pgnForm?.querySelector("#game_index"),
  ]) {
    input?.addEventListener("input", syncStale);
    input?.addEventListener("change", syncStale);
  }

  async function restoreGameWorkspace() {
    const loaded = await loadOrMigrateUnifiedWorkspace();
    if (!loaded.ok) {
      setWorkspaceStatus(uiText.workspace_corrupt, true);
      return;
    }
    const record = loaded.record;
    const current =
      record?.current?.source === "game" ? record.current : null;
    if (!current) {
      if (workspaceRestore) {
        workspaceRestore.hidden = true;
      }
      return;
    }
    let estimatedLinesUpdated = false;
    lastRunInput = current.input || currentGameInput();
    estimatedWdlLocked = Boolean(current.engine?.wdlFallback);
    if (
      current.result &&
      (current.result.schema_version !== SCHEMA_VERSION ||
        current.result.rules_version !== RULES_VERSION)
    ) {
      await updateUnifiedWorkspace((record) => {
        record.current = null;
        return record;
      });
      markCurrentResultSource(null);
      setWorkspaceStatus(uiText.workspace_rules_updated, false);
      if (workspaceRestore) {
        workspaceRestore.hidden = true;
      }
      return;
    }
    const sameGame =
      current.gameData?.start_fen === game.start_fen &&
      current.gameData?.moves?.length === game.moves.length &&
      current.gameData?.moves?.every(
        (move, index) => move.uci === game.moves[index].uci
      );
    if (!sameGame) {
      return;
    }
    if (
      !engineSettingsCompatible(
        current.engine,
        analysisSettings,
        engineCandidatesForSettings[0].runtime
      )
    ) {
      if (!window.confirm(
        uiText.engine_changed_game_confirm
      )) {
        return;
      }
      await updateUnifiedWorkspace((record) => {
        record.current = null;
        return record;
      });
      markCurrentResultSource(null);
      setWorkspaceStatus(uiText.workspace_invalidated, true);
      return;
    }
    if (current.engine?.mixed) {
      mixedRuntime = true;
      engineRuntime = current.engine.runtime || "single-threaded";
      engine.mixedRuntime = true;
      paintRuntime(engineRuntime, true);
      setWorkspaceStatus(root.dataset.runtimeMixedMessage, false);
    } else if (current.engine?.fallback) {
      runtimeFellBack = true;
      engineRuntime = current.engine.runtime || "single-threaded";
      paintRuntime(engineRuntime, false);
      setWorkspaceStatus(root.dataset.runtimeFallbackMessage, false);
    }
    if (Array.isArray(current.engine?.completed)) {
      current.engine.completed.forEach((entry, index) => {
        if (index < completed.length && entry?.lines) {
          completed[index] = entry;
        }
      });
    }
    if (estimatedWdlLocked) {
      stripCompletedWdl();
      normalizedLines.clear();
      estimatedLinesUpdated = true;
    }
    hasStarted = completed.some(Boolean);
    if (current.explanations && typeof current.explanations === "object") {
      Object.assign(explanations, current.explanations);
    }
    summaryExplanation = current.summaryExplanation || null;
    summaryMeta = current.summaryMeta || null;
    if (current.usageTotals) Object.assign(usageTotals, current.usageTotals);
    renderSummary();
    renderUsage();
    if (current.result) {
      await renderGameAnalysis(current.result, true);
      setBusy(false);
    } else if (hasStarted) {
      setBusy(false);
      status.textContent = uiText.restored_positions
        .replace(
          "{completed}",
          String(completed.filter(Boolean).length)
        )
        .replace("{total}", String(total));
    }
    if (estimatedLinesUpdated) {
      await persistGame(
        analysis ? "complete" : "incomplete",
        analysis
      );
    }
    workspaceRestore.hidden = true;
    setStale(false);
    syncStale();
  }

  document.querySelector("[data-game-explanation-generate]")?.addEventListener(
    "click",
    async () => {
      if (explanationBusy || activePly <= 0 || !analysis) return;
      if (stale) {
        explanationStatus.textContent = staleElement?.textContent || "";
        return;
      }
      const data = analysis.plies[activePly - 1];
      if (!data?.is_key) {
        explanationStatus.textContent = uiText.key_only_explanation;
        return;
      }
      const target = currentGameTarget(activePly);
      if (!target) return;
      explanationBusy = true;
      try {
        const profile = loadLlmProfile();
        if (!profile) {
          explanationStatus.textContent =
            llmText.configure_profile;
          return;
        }
        if (!profileRequestReady(profile)) {
          explanationStatus.textContent =
            llmText.confirm_request;
          return;
        }
        if (!llmUnlocked()) {
          const unlocked = await unlockLlm(explanationPassphrase.value, profile);
          if (!unlocked.ok) {
            explanationStatus.textContent =
              llmText.unlock_failed;
            return;
          }
        }
        explanationStatus.textContent = llmText.generating;
        const payload = singleGameExplanationPayload(target);
        const result = await requestExplanation(profile, payload);
        if (!result.ok) {
          explanationStatus.textContent = failureMessage(
            result.code,
            uiText.explanation_failed_generic
          );
          return;
        }
        explanations[activePly] = {
          explanation: result.explanation,
          meta: {
            language: profile.language,
            audience: profile.audience,
            provider: profile.provider,
            model: profile.model,
            fingerprint: explanationFingerprint(payload, profile),
          },
          usage: result.usage || null,
        };
        renderGameExplanation(activePly);
        await persistGame(analysis ? "complete" : "incomplete", analysis);
        explanationStatus.textContent = llmText.explanation_ready;
      } catch (error) {
        explanationStatus.textContent = uiText.explanation_failed_generic;
      } finally {
        explanationBusy = false;
      }
    }
  );
  document.querySelector("[data-game-explanation-lock]")?.addEventListener(
    "click",
    () => {
      lockLlm();
      explanationStatus.textContent = llmText.locked;
    }
  );
  detailExplain?.addEventListener("click", () => {
    document
      .querySelector(
        '[data-analysis-tablist] [data-tab-name="explanations"]'
      )
      ?.click();
    explanationGenerate?.focus();
  });

  summaryRetry?.addEventListener("click", async () => {
    if (!lastSummaryProfile) return;
    if (stale) {
      batchStatus.textContent = staleElement?.textContent || "";
      return;
    }
    const profile = await ensureLlmReady();
    if (!profile) return;
    const result = await requestOverallSummary(
      profile,
      {
        game: {
          white: game.white,
          black: game.black,
          result: game.result,
          mainline: compactGame(),
        },
        key_plies: analysis.key_plies,
      }
    );
    if (!result.ok) {
      batchStatus.textContent = failureMessage(
        result.code,
        uiText.summary_retry_failed
      );
      return;
    }
    summaryExplanation = result.summary;
    summaryMeta = {
      language: profile.language,
      audience: profile.audience,
      provider: profile.provider,
      model: profile.model,
    };
    summaryRetry.hidden = true;
    addUsage(result.usage);
    renderSummary();
    await persistGame(analysis ? "complete" : "incomplete", analysis);
    batchStatus.textContent = uiText.overall_summary_complete;
  });
  batchPreview?.addEventListener("click", () => {
    void prepareBatch();
  });
  batchGenerate?.addEventListener("click", async () => {
    const profile = await ensureLlmReady();
    if (profile) await generateBatches(profile);
  });
  batchRetry?.addEventListener("click", async () => {
    if (pendingBatchIndex === null) return;
    const profile = await ensureLlmReady();
    if (profile) await generateBatches(profile, pendingBatchIndex);
  });
  batchCancel?.addEventListener("click", () => {
    batchController?.abort();
    batchStatus.textContent = uiText.summary_cancelling;
    batchWarning.hidden = false;
  });

  showBoard(game.start_fen).catch(() => showError(labels.board));
  root.dataset.gameReady = "true";
  void restoreGameWorkspace();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeGameAnalysis);
} else {
  initializeGameAnalysis();
}
