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
  requestOverallSummary,
  unlockLlm,
} from "/static/js/analysis-llm.js";
import {
  clearUnifiedWorkspace,
  engineSettingsCompatible,
  engineSnapshot,
  loadOrMigrateUnifiedWorkspace,
  markCurrentResultSource,
  updateUnifiedWorkspace,
} from "/static/js/analysis-workspace.js";
import {
  buildPositionMarkdown,
  collectExportText,
  downloadText,
  exportPgn,
} from "/static/js/analysis-export.js";
import { credentialSecurityAvailable } from "/static/js/analysis-credential.js";
import {
  ANALYSIS_DEPTH,
  UNLIMITED_TIME_BUDGET,
  normalizeTimeBudget,
} from "/static/js/analysis-config.js";
import {
  formatTimeBudget,
  provenanceComplete,
} from "/static/js/analysis-provenance.js";
import { loadAnalysisSettings } from "/static/js/analysis-settings.js";
import {
  lineSetsWdlStatus,
  lineWdlStatus,
  withoutWdl,
} from "/static/js/analysis-wdl.js";
import { renderFactGroups } from "/static/js/analysis-facts.js";
import { readMessages } from "/static/js/ui-messages.js";

const SEARCH_DEPTH = ANALYSIS_DEPTH;
const INITIAL_SETTINGS = loadAnalysisSettings();
const INIT_TIMEOUT_MS = 30000;
const STOP_TIMEOUT_MS = 2000;
const LITE_SINGLE_URL =
  "/static/vendor/stockfish/stockfish-19-lite-single.js";
const LITE_MULTI_URL =
  "/static/vendor/stockfish/stockfish-19-lite-multi.js";
const FULL_SINGLE_URL =
  "/static/vendor/stockfish/stockfish-19-single.js";

export function engineCandidates(resource) {
  const single = {
    url: LITE_SINGLE_URL,
    threads: 1,
    runtime: "single-threaded",
  };
  if (resource === "full") {
    return [
      {
        url: FULL_SINGLE_URL,
        threads: 1,
        runtime: "single-threaded",
      },
    ];
  }
  const threads = Math.max(
    1,
    Math.min(4, Number(window.navigator?.hardwareConcurrency) || 1)
  );
  const isolated =
    window.isSecureContext &&
    window.crossOriginIsolated &&
    typeof window.SharedArrayBuffer !== "undefined" &&
    typeof window.Worker !== "undefined" &&
    threads > 1;
  if (!isolated) {
    return [single];
  }
  return [
    {
      url: LITE_MULTI_URL,
      threads,
      runtime: "multithreaded",
    },
    single,
  ];
}

class EngineError extends Error {}
class AnalysisRequestError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

class EngineSupervisor {
  constructor(candidates, onInfo, { onRuntime = null, settings = null } = {}) {
    this.candidates =
      Array.isArray(candidates) && candidates.length
        ? candidates
        : [
            {
              url: LITE_SINGLE_URL,
              threads: 1,
              runtime: "single-threaded",
            },
          ];
    this.candidateIndex = 0;
    this.onInfo = onInfo;
    this.onRuntime = onRuntime;
    const requested = settings || {};
    const displayMultipv = Number.isInteger(requested.multipv)
      ? Math.min(5, Math.max(1, requested.multipv))
      : INITIAL_SETTINGS.multipv;
    this.settings = {
      multipv: displayMultipv,
      engineMultipv: Math.max(3, displayMultipv),
      depth: SEARCH_DEPTH,
      timeBudget: normalizeTimeBudget(requested.timeBudget),
    };
    this.mixedRuntime = false;
    this.hasCompletedSearch = false;
    this.fallbackNoticeSent = false;
    this.worker = null;
    this.ready = false;
    this.initPhase = "uci";
    this.initTimer = null;
    this.readyWaiters = [];
    this.activeJob = null;
  }

  get busy() {
    return this.activeJob !== null;
  }

  configure({ candidates = null, settings = null } = {}) {
    if (this.activeJob) {
      return false;
    }
    if (Array.isArray(candidates) && candidates.length) {
      this.candidates = candidates;
      this.candidateIndex = 0;
      this.mixedRuntime = false;
      this.hasCompletedSearch = false;
      this.fallbackNoticeSent = false;
    }
    if (settings) {
      const displayMultipv = Number.isInteger(settings.multipv)
        ? Math.min(5, Math.max(1, settings.multipv))
        : this.settings.multipv;
      this.settings = {
        multipv: displayMultipv,
        engineMultipv: Math.max(3, displayMultipv),
        depth: SEARCH_DEPTH,
        timeBudget: normalizeTimeBudget(settings.timeBudget),
      };
    }
    this._terminateWorker();
    return true;
  }

  analyze(fen) {
    if (this.activeJob) {
      throw new EngineError("The engine is already analyzing.");
    }
    const job = this._newJob(fen);
    this.activeJob = job;
    this._prepareAndSearch(job);
    return job.promise;
  }

  async cancel() {
    const job = this.activeJob;
    if (!job) {
      this._terminateWorker();
      return;
    }
    if (job.cancelled) {
      return job.promise;
    }
    job.cancelled = true;
    if (this.ready && this.worker) {
      this.worker.postMessage("stop");
      job.stopTimer = setTimeout(() => {
        if (this.activeJob !== job) {
          return;
        }
        this._terminateWorker();
        this._finishJob(job, { cancelled: true });
      }, STOP_TIMEOUT_MS);
    } else {
      this._terminateWorker();
      this._finishJob(job, { cancelled: true });
    }
    return job.promise;
  }

  _newJob(fen) {
    const job = {
      fen,
      cancelled: false,
      settled: false,
      stopTimer: null,
      lines: new Map(),
      depth: null,
      nps: null,
      rootMove: null,
      resolve: null,
      reject: null,
      promise: null,
    };
    job.promise = new Promise((resolve, reject) => {
      job.resolve = resolve;
      job.reject = reject;
    });
    return job;
  }

  async _prepareAndSearch(job) {
    try {
      await this._ensureReady();
    } catch (error) {
      if (job.cancelled) {
        this._finishJob(job, { cancelled: true });
      } else {
        this._finishJob(job, { error: new EngineError(String(error)) });
      }
      return;
    }
    if (this.activeJob !== job) {
      return;
    }
    if (job.cancelled) {
      this._finishJob(job, { cancelled: true });
      return;
    }
    this.worker.postMessage(`position fen ${job.fen}`);
    const timeBudget = this.settings.timeBudget;
    const timeClause =
      timeBudget === null ? "" : ` movetime ${timeBudget}`;
    this.worker.postMessage(
      `go depth ${this.settings.depth}${timeClause}`
    );
  }

  _ensureReady() {
    if (this.ready) {
      return Promise.resolve();
    }
    if (!this.worker) {
      this._discardWorker(false);
      this._createWorker();
    }
    return new Promise((resolve, reject) => {
      this.readyWaiters.push({ resolve, reject });
    });
  }

  _createWorker() {
    const candidate = this.candidates[this.candidateIndex];
    let worker;
    try {
      worker = new Worker(candidate.url);
    } catch (error) {
      queueMicrotask(() => this._onEngineFailure());
      return;
    }
    this.worker = worker;
    this.ready = false;
    this.initPhase = "uci";
    worker.onmessage = (event) => {
      if (this.worker === worker) {
        this._onMessage(event);
      }
    };
    worker.onerror = () => {
      if (this.worker === worker) {
        this._onEngineFailure();
      }
    };
    this.initTimer = setTimeout(() => {
      if (this.worker === worker && !this.ready) {
        this._onEngineFailure();
      }
    }, INIT_TIMEOUT_MS);
    worker.postMessage("uci");
  }

  _onMessage(event) {
    const text = this._messageText(event);
    if (!text) {
      return;
    }
    if (!this.ready) {
      this._handleInitialization(text.trim());
      return;
    }
    const job = this.activeJob;
    if (!job) {
      return;
    }
    if (text.startsWith("info ")) {
      this._handleInfo(job, text);
    } else if (text.startsWith("bestmove")) {
      const bestMove = text.split(/\s+/)[1] || null;
      if (job.cancelled) {
        this._finishJob(job, { cancelled: true });
      } else {
        const lines = [...job.lines.values()]
          .sort((left, right) => left.multipv - right.multipv)
          .slice(0, this.settings.engineMultipv);
        if (lines.length === 0) {
          this._finishJob(job, {
            error: new EngineError("Stockfish returned no Candidate Lines."),
          });
        } else {
          this.hasCompletedSearch = true;
          const reachedDepth = Math.max(
            ...lines.map((line) => line.depth)
          );
          const timeCapped =
            this.settings.timeBudget !== null &&
            reachedDepth < this.settings.depth;
          this._finishJob(job, {
            cancelled: false,
            lines,
            bestMove,
            depth: reachedDepth,
            timeCapped,
            nps: job.nps,
            rootMove: job.rootMove || lines[0].pv[0],
          });
        }
      }
    }
  }

  _handleInitialization(text) {
    if (this.initPhase === "uci" && text === "uciok") {
      this.initPhase = "ready";
      const candidate = this.candidates[this.candidateIndex];
      this.worker.postMessage(
        `setoption name MultiPV value ${this.settings.engineMultipv}`
      );
      this.worker.postMessage("setoption name UCI_ShowWDL value true");
      this.worker.postMessage(
        `setoption name Threads value ${candidate.threads}`
      );
      this.worker.postMessage("setoption name Hash value 32");
      this.worker.postMessage("isready");
    } else if (this.initPhase === "ready" && text === "readyok") {
      this.ready = true;
      clearTimeout(this.initTimer);
      this.initTimer = null;
      const candidate = this.candidates[this.candidateIndex];
      const fellBack =
        this.candidateIndex > 0 && !this.fallbackNoticeSent;
      this.fallbackNoticeSent = this.fallbackNoticeSent || fellBack;
      this.onRuntime?.({
        runtime: candidate.runtime,
        threads: candidate.threads,
        mixed: this.mixedRuntime,
        fellBack,
      });
      const waiters = this.readyWaiters;
      this.readyWaiters = [];
      for (const waiter of waiters) {
        waiter.resolve();
      }
    }
  }

  _handleInfo(job, text) {
    const tokens = text.split(/\s+/);
    const info = {
      depth: null,
      multipv: 1,
      nps: null,
      rootMove: null,
      scoreKind: null,
      scoreValue: null,
      wdl: null,
      pv: [],
    };
    for (let index = 1; index < tokens.length; index += 1) {
      const token = tokens[index];
      if (token === "depth") {
        info.depth = Number.parseInt(tokens[index + 1], 10);
        index += 1;
      } else if (token === "multipv") {
        info.multipv = Number.parseInt(tokens[index + 1], 10);
        index += 1;
      } else if (token === "nps") {
        info.nps = Number.parseInt(tokens[index + 1], 10);
        index += 1;
      } else if (token === "currmove") {
        info.rootMove = tokens[index + 1] || null;
        index += 1;
      } else if (token === "score") {
        info.scoreKind = tokens[index + 1] || null;
        info.scoreValue = Number.parseInt(tokens[index + 2], 10);
        index += 2;
      } else if (token === "wdl") {
        const values = tokens.slice(index + 1, index + 4).map(Number);
        if (
          values.length === 3 &&
          values.every((value) => Number.isInteger(value) && value >= 0) &&
          values.reduce((sum, value) => sum + value, 0) === 1000
        ) {
          info.wdl = {
            win: values[0] / 1000,
            draw: values[1] / 1000,
            loss: values[2] / 1000,
          };
        }
        index += 3;
      } else if (token === "pv") {
        info.pv = tokens.slice(index + 1);
        break;
      }
    }

    if (Number.isFinite(info.depth)) {
      job.depth = info.depth;
    }
    if (Number.isFinite(info.nps)) {
      job.nps = info.nps;
    }
    if (info.rootMove) {
      job.rootMove = info.rootMove;
    }
    this.onInfo({
      depth: job.depth,
      nps: job.nps,
      rootMove: job.rootMove,
    });

    if (
      info.pv.length > 0 &&
      Number.isFinite(info.depth) &&
      Number.isFinite(info.scoreValue) &&
      (info.scoreKind === "cp" || info.scoreKind === "mate")
    ) {
      const previous = job.lines.get(info.multipv);
      if (!previous || info.depth >= previous.depth) {
        job.lines.set(info.multipv, {
          multipv: info.multipv,
          depth: info.depth,
          score: {
            kind: info.scoreKind,
            value: info.scoreValue,
          },
          wdl: info.wdl,
          pv: info.pv,
        });
      }
    }
  }

  _onEngineFailure() {
    const job = this.activeJob;
    if (job?.cancelled) {
      this._discardWorker(true);
      this._finishJob(job, { cancelled: true });
      return;
    }
    const wasReady = this.ready;
    if (this.candidateIndex + 1 < this.candidates.length) {
      this.mixedRuntime =
        this.mixedRuntime || wasReady || this.hasCompletedSearch;
      this._discardWorker(false);
      this.candidateIndex += 1;
      this._createWorker();
      if (wasReady && job) {
        job.lines.clear();
        job.depth = null;
        job.nps = null;
        job.rootMove = null;
        this._prepareAndSearch(job);
      }
      return;
    }
    const error = new EngineError("Stockfish failed.");
    this._discardWorker(true);
    if (job) {
      this._finishJob(job, { error });
    }
  }

  _finishJob(job, outcome) {
    if (job.settled) {
      return;
    }
    job.settled = true;
    if (job.stopTimer !== null) {
      clearTimeout(job.stopTimer);
      job.stopTimer = null;
    }
    if (this.activeJob === job) {
      this.activeJob = null;
    }
    if (outcome.error) {
      job.reject(outcome.error);
    } else {
      job.resolve(outcome);
    }
  }

  _terminateWorker() {
    this._discardWorker(true);
  }

  _discardWorker(rejectWaiters) {
    if (this.worker) {
      this.worker.terminate();
      this.worker = null;
    }
    this.ready = false;
    this.initPhase = "uci";
    if (this.initTimer !== null) {
      clearTimeout(this.initTimer);
      this.initTimer = null;
    }
    if (rejectWaiters) {
      const waiters = this.readyWaiters;
      this.readyWaiters = [];
      for (const waiter of waiters) {
        waiter.reject(new EngineError("Stockfish was stopped."));
      }
    }
  }

  _messageText(event) {
    if (typeof event.data === "string") {
      return event.data;
    }
    if (event.data && typeof event.data.data === "string") {
      return event.data.data;
    }
    return "";
  }
}

function initializeAnalysis() {
  const root = document.querySelector("[data-analysis-root]");
  if (!root) {
    return;
  }
  const uiText = readMessages("ui-message");
  const factText = readMessages("fact-message");
  const usageText = (usage) =>
    usage
      ? uiText.token_usage
          .replace("{prompt}", String(usage.prompt))
          .replace("{completion}", String(usage.completion))
          .replace("{reasoning}", String(usage.reasoning))
          .replace("{total}", String(usage.total))
      : "";

  const form = root.querySelector("[data-analysis-form]");
  const fenInput = root.querySelector("#analysis-fen");
  const moveInput = root.querySelector("[data-analysis-move-input]");
  const startButton = root.querySelector("[data-analysis-start]");
  const cancelButton = root.querySelector("[data-analysis-cancel]");
  const restartButton = root.querySelector("[data-analysis-restart]");
  const statusElement = root.querySelector("[data-analysis-status]");
  const staleElement = root.querySelector("[data-analysis-stale]");
  const resultSourceElement = root.querySelector(
    "[data-analysis-result-source]"
  );
  const sourceLinks = [
    ...document.querySelectorAll("[data-analysis-source-link]"),
  ];
  const errorElement = root.querySelector("[data-analysis-error]");
  const moveErrorElement = root.querySelector("[data-analysis-move-error]");
  const emptyState = root.querySelector("[data-analysis-empty]");
  const resultElement = root.querySelector("[data-analysis-result]");
  const boardImage = root.querySelector("[data-analysis-board]");
  const sideElement = root.querySelector("[data-analysis-side]");
  const evaluationElement = root.querySelector("[data-analysis-evaluation]");
  const terminalElement = root.querySelector("[data-analysis-terminal]");
  const telemetryElement = root.querySelector("[data-analysis-telemetry]");
  const depthElement = root.querySelector("[data-analysis-depth]");
  const npsElement = root.querySelector("[data-analysis-nps]");
  const rootMoveElement = root.querySelector("[data-analysis-root-move]");
  const assessmentSection = root.querySelector(
    "[data-analysis-assessment]"
  );
  const assessmentEmpty = root.querySelector("[data-assessment-empty]");
  const assessmentActual = root.querySelector("[data-assessment-actual]");
  const assessmentBest = root.querySelector("[data-assessment-best]");
  const assessmentBestPv = root.querySelector(
    "[data-assessment-best-pv]"
  );
  const assessmentEvalBefore = root.querySelector(
    "[data-assessment-eval-before]"
  );
  const assessmentEvalAfter = root.querySelector(
    "[data-assessment-eval-after]"
  );
  const assessmentWinBefore = root.querySelector(
    "[data-assessment-win-before]"
  );
  const assessmentWinAfter = root.querySelector(
    "[data-assessment-win-after]"
  );
  const assessmentMateBefore = root.querySelector(
    "[data-assessment-mate-before]"
  );
  const assessmentMateAfter = root.querySelector(
    "[data-assessment-mate-after]"
  );
  const assessmentKeyBadge = root.querySelector(
    "[data-assessment-key-badge]"
  );
  const assessmentExplain = root.querySelector(
    "[data-assessment-explain]"
  );
  const positionFacts = root.querySelector("[data-position-facts]");
  const assessmentQuality = root.querySelector("[data-assessment-quality]");
  const assessmentTags = root.querySelector("[data-assessment-tags]");
  const assessmentLossPct = root.querySelector(
    "[data-assessment-loss-pct]"
  );
  const assessmentCpl = root.querySelector("[data-assessment-cpl]");
  const assessmentTurning = root.querySelector(
    "[data-assessment-turning]"
  );
  const assessmentEvidence = root.querySelector(
    "[data-assessment-evidence]"
  );
  const assessmentWdl = root.querySelector("[data-assessment-wdl]");
  const assessmentWdlBefore = root.querySelector(
    "[data-assessment-wdl-before]"
  );
  const assessmentWdlAfter = root.querySelector(
    "[data-assessment-wdl-after]"
  );
  const assessmentTurningNote = root.querySelector(
    "[data-assessment-turning-note]"
  );
  const assessmentOnlyLegal = root.querySelector(
    "[data-assessment-only-legal]"
  );
  const evidenceElement = root.querySelector("[data-analysis-evidence]");
  const provenanceElement = root.querySelector(
    "[data-analysis-provenance]"
  );
  const assessmentOutcome = root.querySelector(
    "[data-assessment-outcome]"
  );
  const assessmentAfterFen = root.querySelector(
    "[data-assessment-after-fen]"
  );
  const linesSection = root.querySelector("[data-analysis-lines-section]");
  const linesElement = root.querySelector("[data-analysis-lines]");
  const playbackSection = root.querySelector("[data-analysis-playback]");
  const playbackStatus = root.querySelector("[data-playback-status]");
  const playbackPrevious = root.querySelector("[data-playback-prev]");
  const playbackNext = root.querySelector("[data-playback-next]");
  const playbackReset = root.querySelector("[data-playback-reset]");
  const workspaceStatus = root.querySelector("[data-workspace-status]");
  const workspaceRestore = root.querySelector("[data-workspace-restore]");
  const workspaceDiscard = root.querySelector("[data-workspace-discard]");
  const explanationSection = root.querySelector("[data-explanation-section]");
  const explanationKeyHint = root.querySelector(
    "[data-explanation-key-hint]"
  );
  const explanationOutput = root.querySelector("[data-explanation-output]");
  const explanationSummary = root.querySelector("[data-explanation-summary]");
  const explanationBestRationale = root.querySelector(
    "[data-explanation-best-rationale]"
  );
  const explanationMissed = root.querySelector(
    "[data-explanation-missed]"
  );
  const explanationConsequences = root.querySelector(
    "[data-explanation-consequences]"
  );
  const explanationAlternatives = root.querySelector("[data-explanation-alternatives]");
  const explanationUncertainty = root.querySelector("[data-explanation-uncertainty]");
  const explanationStale = root.querySelector("[data-explanation-stale]");
  const explanationPassphrase = root.querySelector("[data-explanation-passphrase]");
  const explanationStatus = root.querySelector("[data-explanation-status]");
  const explanationUsage = root.querySelector("[data-explanation-usage]");
  const explanationGenerate = root.querySelector(
    "[data-explanation-generate]"
  );
  const positionSummaryPlan = root.querySelector("[data-position-summary-plan]");
  const positionSummaryPreview = root.querySelector("[data-position-summary-preview]");
  const positionSummaryConfirm = root.querySelector("[data-position-summary-confirm]");
  const positionSummaryCancel = root.querySelector("[data-position-summary-cancel]");
  const positionSummaryWarning = root.querySelector("[data-position-summary-warning]");
  const positionSummaryStatus = root.querySelector("[data-position-summary-status]");
  const positionSummaryResult = root.querySelector("[data-position-summary-result]");
  const positionSummaryText = root.querySelector("[data-position-summary-text]");
  const positionSummaryUncertainty = root.querySelector("[data-position-summary-uncertainty]");
  const positionSummaryStale = root.querySelector("[data-position-summary-stale]");
  const positionSummaryRetry = root.querySelector("[data-position-summary-retry]");
  const positionSummaryUsage = root.querySelector("[data-position-summary-usage]");
  const exportExplanations = document.querySelector(
    "[data-position-export-explanations]"
  );
  const exportPgnButton = document.querySelector("[data-position-export-pgn]");
  const exportMarkdownButton = document.querySelector(
    "[data-position-export-markdown]"
  );
  const exportStatus = document.querySelector("[data-position-export-status]");
  const exportText = collectExportText();

  const messages = {
    validating: root.dataset.labelValidating,
    preparing: root.dataset.labelPreparing,
    analyzing: root.dataset.labelAnalyzing,
    analyzingMove: root.dataset.labelAnalyzingMove,
    stopping: root.dataset.labelStopping,
    restarting: root.dataset.labelRestarting,
    complete: root.dataset.labelComplete,
    cancelled: root.dataset.labelCancelled,
    stopped: root.dataset.labelStopped,
    rulesUpdated: root.dataset.labelRulesUpdated,
    sourcePosition: root.dataset.sourcePosition,
    stale: staleElement?.textContent || "",
    ready: root.dataset.labelReady,
    restored: uiText.workspace_restored,
    workspaceUnsaved: uiText.workspace_unsaved,
    workspaceCorrupt: uiText.workspace_corrupt,
    workspaceInvalidated: uiText.workspace_invalidated,
    errors: {
      placement_only: root.dataset.errorPlacementOnly,
      invalid_fen: root.dataset.errorInvalidFen,
      illegal_position: root.dataset.errorIllegalPosition,
      invalid_move: root.dataset.errorInvalidMove,
      invalid_origin: root.dataset.errorInvalidOrigin,
      invalid_request: root.dataset.errorInvalidRequest,
      request_too_large: root.dataset.errorRequestTooLarge,
      invalid_candidate_line: root.dataset.errorInvalidCandidateLine,
      wdl_source_mismatch: root.dataset.errorWdlSourceMismatch,
    },
    network: root.dataset.errorNetwork,
    engine: root.dataset.errorEngine,
    sides: {
      white: root.dataset.sideWhite,
      black: root.dataset.sideBlack,
    },
    mates: {
      white: root.dataset.mateWhite,
      black: root.dataset.mateBlack,
    },
    terminals: {
      "checkmate:white": root.dataset.terminalCheckmateWhite,
      "checkmate:black": root.dataset.terminalCheckmateBlack,
      stalemate: root.dataset.terminalStalemate,
      insufficient_material: root.dataset.terminalInsufficientMaterial,
      seventyfive_moves: root.dataset.terminalSeventyfiveMoves,
    },
    moveClasses: {
      normal: "",
      inaccuracy: root.dataset.moveClassInaccuracy,
      mistake: root.dataset.moveClassMistake,
      blunder: root.dataset.moveClassBlunder,
    },
    tags: {
      best: root.dataset.tagBest,
      great: root.dataset.tagGreat,
    },
    turnings: {
      non_turning: root.dataset.turningNonTurning,
      light: root.dataset.turningLight,
      significant: root.dataset.turningSignificant,
      decisive: root.dataset.turningDecisive,
      degraded: root.dataset.turningDegraded,
    },
    nativeWdl: root.dataset.labelNativeWdl,
    estimatedWdl: root.dataset.labelEstimatedWdl,
    possibleDecisive: root.dataset.labelPossibleDecisive,
    mateLoss: root.dataset.labelMateLoss,
  };

  const numberFormat = new Intl.NumberFormat(document.documentElement.lang);
  const SCHEMA_VERSION = Number(root.dataset.schemaVersion || 2);
  const RULES_VERSION = root.dataset.rulesVersion || "";
  const analysisSettings = {
    multipv: INITIAL_SETTINGS.multipv,
    resource: INITIAL_SETTINGS.resource,
    timeBudget: INITIAL_SETTINGS.timeBudget,
  };
  const runtimeElement = root.querySelector("[data-engine-runtime]");
  const runtimeText = {
    checking: root.dataset.runtimeChecking,
    multithreaded: root.dataset.runtimeMultithreaded,
    single: root.dataset.runtimeSingle,
    mixed: root.dataset.runtimeMixed,
  };
  let engineCandidatesForSettings = engineCandidates(
    analysisSettings.resource
  );
  let engineRuntime = engineCandidatesForSettings[0].runtime;
  let mixedRuntime = false;
  let runtimeFellBack = false;
  function paintRuntime(runtime, mixed = false) {
    if (!runtimeElement) return;
    const label =
      runtime === "multithreaded"
        ? runtimeText.multithreaded
        : runtime === "checking"
          ? runtimeText.checking
          : runtimeText.single;
    runtimeElement.textContent =
      `${label}` +
      (mixed ? ` · ${runtimeText.mixed}` : "") +
      ` · depth ${SEARCH_DEPTH}`;
  }
  paintRuntime("checking");
  const engine = new EngineSupervisor(
    engineCandidatesForSettings,
    (info) => {
      if (root.dataset.analysisState === "preparing") {
        setStatus("analyzing");
      }
      if (root.dataset.analysisState !== "analyzing") {
        return;
      }
      updateTelemetry(info);
    },
    {
      onRuntime: ({ runtime, mixed, fellBack }) => {
        engineRuntime = runtime;
        mixedRuntime = mixed;
        runtimeFellBack = runtimeFellBack || fellBack;
        paintRuntime(runtime, mixed);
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
    analysisSettings.multipv = next.multipv;
    analysisSettings.resource = next.resource;
    analysisSettings.timeBudget = next.timeBudget;
    engineCandidatesForSettings = engineCandidates(analysisSettings.resource);
    const applied = engine.configure({
      candidates: engineCandidatesForSettings,
      settings: {
        multipv: analysisSettings.multipv,
        timeBudget: analysisSettings.timeBudget,
      },
    });
    if (!applied) {
      return;
    }
    engineRuntime = engineCandidatesForSettings[0].runtime;
    mixedRuntime = false;
    runtimeFellBack = false;
    paintRuntime("checking");
    activeResult = null;
    activeAssessment = null;
    resultElement.hidden = true;
    emptyState.hidden = false;
    resetEngineDisplay();
    setStale(false);
    if (workspaceRecord) {
      if (workspaceRecord.current?.source === "position") {
        workspaceRecord.current = null;
      }
      markCurrentResultSource(workspaceRecord.current?.source || null);
      const draft = currentDraft();
      void updateUnifiedWorkspace((record) => {
        if (record.current?.source === "position") {
          record.current = null;
        }
        record.drafts.position = draft;
        return record;
      });
    }
    setStatus("ready");
    statusElement.textContent = uiText.settings_changed_restart;
    setWorkspaceStatus(uiText.workspace_invalidated, false);
  });

  const credentialFeaturesAvailable = credentialSecurityAvailable();

  let runSequence = 0;
  let activeAbort = null;
  let activePosition = null;
  let busy = false;
  let activeAssessment = null;
  let activeResult = null;
  let estimatedWdlLocked = false;
  let lastRunInput = null;
  let workspaceRecord = null;
  let workspaceReady = false;
  let resolveWorkspaceReady = null;
  const workspaceReadyPromise = new Promise((resolve) => {
    resolveWorkspaceReady = resolve;
  });
  let draftSaveTimer = null;
  let stale = false;
  let summaryController = null;
  let summaryBusy = false;
  let cancellationRequested = false;
  let originalBoardUri = null;
  let currentLines = [];
  let selectedLineIndex = null;
  let playbackStep = 0;
  let playbackToken = 0;
  const boardCache = new Map();

  function setStatus(kind) {
    statusElement.textContent = messages[kind] || "";
    root.dataset.analysisState = kind;
  }

  function updateTelemetry(info) {
    if (info.depth !== null) {
      depthElement.textContent = String(info.depth);
    }
    if (info.nps !== null) {
      npsElement.textContent = numberFormat.format(info.nps);
    }
    if (info.rootMove) {
      rootMoveElement.textContent = info.rootMove;
    }
    telemetryElement.hidden = false;
  }

  function setWorkspaceStatus(text, isError = false) {
    if (!workspaceStatus) {
      return;
    }
    workspaceStatus.textContent = text;
    workspaceStatus.hidden = !text;
    workspaceStatus.dataset.error = isError ? "true" : "false";
  }

  function currentDraft() {
    return {
      fen: fenInput.value.trim(),
      move: moveInput.value.trim(),
    };
  }

  function positionCurrent(status, result = null) {
    return {
      source: "position",
      input: lastRunInput || currentDraft(),
      settings: { ...analysisSettings },
      engine: engineSnapshot(
        analysisSettings,
        engineRuntime,
        mixedRuntime,
        runtimeFellBack
      ),
      presentation: {
        language: document.documentElement.lang,
        audience: "club",
      },
      status,
      result,
    };
  }

  function setStale(value) {
    stale = Boolean(value);
    if (staleElement) {
      staleElement.hidden = !stale;
    }
    if (explanationGenerate) {
      explanationGenerate.disabled =
        stale || !activeAssessment?.is_key;
    }
    if (positionSummaryPreview) {
      positionSummaryPreview.disabled = stale;
    }
    if (positionSummaryConfirm) {
      positionSummaryConfirm.disabled = stale;
    }
  }

  function syncStaleState() {
    const draft = currentDraft();
    setStale(
      Boolean(
        activeResult &&
          lastRunInput &&
          (draft.fen !== lastRunInput.fen ||
            draft.move !== lastRunInput.move)
      )
    );
  }

  async function persistDraft() {
    if (!workspaceReady) {
      return;
    }
    const draft = currentDraft();
    const saved = await updateUnifiedWorkspace((record) => {
      record.drafts.position = draft;
      return record;
    });
    if (!saved.ok) {
      setWorkspaceStatus(messages.workspaceUnsaved, true);
    } else {
      workspaceRecord = saved.record;
      if (workspaceDiscard) {
        workspaceDiscard.hidden = false;
      }
    }
  }

  function scheduleDraftSave() {
    syncStaleState();
    if (draftSaveTimer !== null) {
      clearTimeout(draftSaveTimer);
    }
    draftSaveTimer = setTimeout(() => {
      draftSaveTimer = null;
      void persistDraft();
    }, 250);
  }

  async function persistPosition(status, result = null) {
    workspaceReady = true;
    const current = positionCurrent(status, result);
    const saved = await updateUnifiedWorkspace((record) => {
      record.drafts.position = current.input;
      record.current = current;
      return record;
    });
    if (!saved.ok) {
      setWorkspaceStatus(messages.workspaceUnsaved, true);
    } else {
      workspaceRecord = saved.record;
      markCurrentResultSource("position");
      if (workspaceDiscard) {
        workspaceDiscard.hidden = false;
      }
      if (workspaceStatus?.dataset.error === "true") {
        setWorkspaceStatus("");
      }
    }
  }

  function displaySavedResult(current) {
    const result = current.result;
    if (!result || !result.lines) {
      return false;
    }
    showPosition(result.position);
    renderPositionProvenance(result.wdlStatus || null, result.engine);
    if (resultSourceElement) {
      resultSourceElement.textContent = messages.sourcePosition;
    }
    activeResult = result;
    if (result.position.terminal) {
      return true;
    }
    updateTelemetry(result.telemetry || { depth: null, nps: null, rootMove: null });
    renderLines(result.lines);
    if (result.assessment) {
      activeAssessment = result.assessment;
      renderAssessment(result.assessment);
    }
    explanationSection.hidden = !credentialFeaturesAvailable;
    renderExplanation(result.explanation, result.explanationMeta);
    renderPositionSummary(result.summaryExplanation, result.summaryMeta);
    setStale(false);
    setStatus("restored");
    return true;
  }

  function applyMigratedPreferences(record) {
    const saved = record.preferences?.settings;
    if (!saved || typeof saved !== "object") {
      return;
    }
    const multipv =
      Number.isInteger(saved.multipv) &&
      saved.multipv >= 1 &&
      saved.multipv <= 5
        ? saved.multipv
        : analysisSettings.multipv;
    const resource = saved.resource === "full" ? "full" : "lite";
    const timeBudget =
      saved.timeBudget === undefined
        ? analysisSettings.timeBudget
        : normalizeTimeBudget(saved.timeBudget);
    analysisSettings.multipv = multipv;
    analysisSettings.resource = resource;
    analysisSettings.timeBudget = timeBudget;
    try {
      window.localStorage.setItem(
        "chessfen.analysis.settings.v1",
        JSON.stringify({ multipv, resource, timeBudget })
      );
    } catch (error) {
      /* The migrated record still preserves the draft without storage. */
    }
    const multipvSelect = root.querySelector("[data-setting-multipv]");
    const resourceSelect = root.querySelector("[data-setting-resource]");
    const timeBudgetSelect = root.querySelector(
      "[data-setting-time-budget]"
    );
    if (multipvSelect) multipvSelect.value = String(multipv);
    if (resourceSelect) resourceSelect.value = resource;
    if (timeBudgetSelect) {
      timeBudgetSelect.value =
        timeBudget === null
          ? UNLIMITED_TIME_BUDGET
          : String(timeBudget);
    }
    engineCandidatesForSettings = engineCandidates(resource);
    engineRuntime = engineCandidatesForSettings[0].runtime;
    engine.configure({
      candidates: engineCandidatesForSettings,
      settings: { multipv, timeBudget },
    });
    paintRuntime("checking");
  }

  async function restorePositionWorkspace() {
    const loaded = await loadOrMigrateUnifiedWorkspace();
    try {
      if (!loaded.ok) {
        setWorkspaceStatus(messages.workspaceCorrupt, true);
        return;
      }
      const record = loaded.record;
      if (!record) {
        return;
      }
      workspaceRecord = record;
      markCurrentResultSource(record.current?.source || null);
      const draft = record.drafts.position;
      fenInput.value = draft.fen || "";
      moveInput.value = draft.move || "";
      if (loaded.migrated) {
      applyMigratedPreferences(record);
      setStatus("ready");
      statusElement.textContent = messages.rulesUpdated;
      setWorkspaceStatus(messages.rulesUpdated, false);
      setStale(false);
      if (workspaceDiscard) {
        workspaceDiscard.hidden = false;
      }
      return;
    }
    const current = record.current;
    if (current?.source !== "position") {
      setStale(false);
      return;
    }
    if (
      current.result &&
      (current.result.schemaVersion !== SCHEMA_VERSION ||
        current.result.rulesVersion !== RULES_VERSION)
    ) {
      workspaceRecord.current = null;
      await updateUnifiedWorkspace((record) => {
        record.current = null;
        return record;
      });
      markCurrentResultSource(record.current?.source || null);
      setStatus("ready");
      statusElement.textContent = messages.rulesUpdated;
      setWorkspaceStatus(messages.rulesUpdated, false);
      setStale(false);
      return;
    }
    lastRunInput = current.input || currentDraft();
    if (
      !engineSettingsCompatible(
        current.engine,
        analysisSettings,
        engineCandidatesForSettings[0].runtime
      )
    ) {
      const accepted = window.confirm(
        uiText.engine_changed_input_confirm
      );
      if (!accepted) {
        return;
      }
      workspaceRecord.current = null;
      await updateUnifiedWorkspace((record) => {
        record.current = null;
        return record;
      });
      markCurrentResultSource(null);
      setWorkspaceStatus(messages.workspaceInvalidated, true);
      setStale(false);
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
    if (!displaySavedResult(current)) {
      setStatus("ready");
      setStale(false);
    }
    syncStaleState();
    setBusy(false);
    if (workspaceRestore) {
      workspaceRestore.hidden = true;
    }
    if (workspaceDiscard) {
      workspaceDiscard.hidden = false;
    }
    } finally {
      workspaceReady = true;
      root.dataset.workspaceReady = "true";
      resolveWorkspaceReady?.();
      resolveWorkspaceReady = null;
    }
  }

  workspaceDiscard?.addEventListener("click", async () => {
    if (!window.confirm(uiText.workspace_discard_confirm)) return;
    const result = await clearUnifiedWorkspace();
    if (!result.ok) return;
    workspaceRecord = null;
    workspaceDiscard.hidden = true;
    markCurrentResultSource(null);
    setStale(false);
    setWorkspaceStatus(uiText.workspace_discarded, false);
  });

  fenInput.addEventListener("input", scheduleDraftSave);
  moveInput.addEventListener("input", scheduleDraftSave);
  for (const link of sourceLinks) {
    link.addEventListener("click", async (event) => {
      if (link.getAttribute("aria-current") === "page") {
        return;
      }
      event.preventDefault();
      if (draftSaveTimer !== null) {
        clearTimeout(draftSaveTimer);
        draftSaveTimer = null;
      }
      await workspaceReadyPromise;
      await persistDraft();
      window.location.assign(link.href);
    });
  }

  function clearError() {
    errorElement.textContent = "";
    errorElement.hidden = true;
  }

  function showError(text) {
    errorElement.textContent = text;
    errorElement.hidden = false;
  }

  function clearMoveError() {
    moveErrorElement.textContent = "";
    moveErrorElement.hidden = true;
  }

  function showMoveError(text) {
    moveErrorElement.textContent = text;
    moveErrorElement.hidden = false;
  }

  function clearErrors() {
    clearError();
    clearMoveError();
  }

  function setBusy(value) {
    busy = value;
    startButton.disabled = value;
    fenInput.disabled = value;
    moveInput.disabled = value;
    cancelButton.disabled = !value;
    restartButton.disabled = value
      ? false
      : !activePosition || activePosition.terminal !== null;
    for (const control of document.querySelectorAll(
      "[data-analysis-settings] select"
    )) {
      control.disabled = value;
    }
    root.dataset.busy = value ? "true" : "false";
  }

  function resetPlayback() {
    playbackToken += 1;
    currentLines = [];
    selectedLineIndex = null;
    playbackStep = 0;
    playbackSection.hidden = true;
    playbackStatus.textContent = "";
    playbackPrevious.disabled = true;
    playbackNext.disabled = true;
    playbackReset.disabled = true;
    delete resultElement.dataset.playback;
    for (const button of linesElement.querySelectorAll(
      "[data-candidate-line-button]"
    )) {
      button.setAttribute("aria-pressed", "false");
    }
  }

  function resetEngineDisplay() {
    evaluationElement.textContent = "";
    terminalElement.textContent = "";
    terminalElement.hidden = true;
    telemetryElement.hidden = true;
    depthElement.textContent = "";
    npsElement.textContent = "";
    rootMoveElement.textContent = "";
    assessmentSection.hidden = true;
    if (assessmentEmpty) {
      assessmentEmpty.hidden = false;
    }
    assessmentActual.textContent = "";
    assessmentBest.textContent = "";
    assessmentBestPv.textContent = "";
    assessmentEvalBefore.textContent = "";
    assessmentEvalAfter.textContent = "";
    assessmentWinBefore.textContent = "";
    assessmentWinAfter.textContent = "";
    assessmentMateBefore.textContent = "";
    assessmentMateAfter.textContent = "";
    assessmentKeyBadge.hidden = true;
    assessmentExplain.hidden = true;
    if (positionFacts) {
      positionFacts.replaceChildren();
    }
    assessmentQuality.textContent = "";
    assessmentTags.textContent = "";
    assessmentLossPct.textContent = "";
    assessmentCpl.textContent = "";
    assessmentTurning.textContent = "";
    assessmentEvidence.textContent = "";
    assessmentWdl.hidden = true;
    assessmentWdlBefore.textContent = "";
    assessmentWdlAfter.textContent = "";
    assessmentTurningNote.hidden = true;
    assessmentOnlyLegal.hidden = true;
    assessmentOutcome.textContent = "";
    assessmentOutcome.hidden = true;
    assessmentAfterFen.textContent = "";
    evidenceElement.hidden = true;
    evidenceElement.textContent = "";
    provenanceElement.hidden = true;
    provenanceElement.textContent = "";
    linesElement.replaceChildren();
    linesSection.hidden = true;
    resetPlayback();
  }

  function terminalText(terminal) {
    if (!terminal) {
      return "";
    }
    const terminalKey =
      terminal.kind === "checkmate"
        ? `checkmate:${terminal.winner}`
        : terminal.kind;
    return messages.terminals[terminalKey] || "";
  }

  function showPosition(position) {
    activePosition = position;
    activeAssessment = null;
    activeResult = null;
    setStale(false);
    if (resultSourceElement) {
      resultSourceElement.textContent = messages.sourcePosition;
    }
    renderExplanation(null, null);
    renderPositionSummary(null, null);
    originalBoardUri = position.board_uri;
    boardCache.clear();
    boardCache.set(position.fen, position.board_uri);
    emptyState.hidden = true;
    resultElement.hidden = false;
    boardImage.src = position.board_uri;
    sideElement.textContent = messages.sides[position.side_to_move] || "";
    resetEngineDisplay();
    if (position.terminal) {
      terminalElement.textContent = terminalText(position.terminal);
      terminalElement.hidden = false;
      setStatus("complete");
    }
  }

  function evidenceLabel(status) {
    if (status === "native") {
      return messages.nativeWdl;
    }
    if (status === "estimated") {
      return messages.estimatedWdl;
    }
    return "";
  }

  function renderPositionProvenance(
    status,
    provenance = engineProvenance()
  ) {
    const label = evidenceLabel(status);
    evidenceElement.textContent = label;
    evidenceElement.hidden = !label;
    if (!label) {
      provenanceElement.textContent = "";
      provenanceElement.hidden = true;
      return;
    }
    const budgetText = formatTimeBudget(provenance.time_budget_ms, {
      unlimited: uiText.unlimited,
      unavailable: uiText.not_available,
    });
    const parts = [
      provenance.engine,
      provenance.resource,
      provenance.runtime,
      `${uiText.depth} ${provenance.depth}`,
      `MultiPV ${provenance.engine_multipv}`,
      `${uiText.time_budget} ${budgetText}`,
    ];
    if (Number.isInteger(provenance.reached_depth)) {
      parts.push(
        `${uiText.reached_depth} ${provenance.reached_depth}`
      );
    }
    if (provenance.time_capped) {
      parts.push(uiText.time_capped);
    }
    provenanceElement.textContent = parts.join(" · ");
    provenanceElement.hidden = false;
  }

  function formatWdl(wdl) {
    if (!Array.isArray(wdl) || wdl.length !== 3) {
      return "—";
    }
    const percent = (value) => `${(value * 100).toFixed(1)}%`;
    return `W ${percent(wdl[0])} · D ${percent(wdl[1])} · L ${percent(wdl[2])}`;
  }

  function positionExactFacts(actual) {
    if (!actual) {
      return null;
    }
    return {
      before_fen: actual.before_fen,
      after_fen: actual.after_fen,
      piece: actual.piece,
      captured_piece: actual.captured_piece,
      captured_color: actual.captured_color,
      promotion: actual.promotion,
      is_capture: actual.is_capture,
      is_check: actual.is_check,
      is_checkmate: actual.is_checkmate,
      is_castling: actual.is_castling,
      material_change: actual.material_change,
      legal_move_count: actual.before?.legal_move_count,
      castling_rights_before: actual.before?.castling_rights,
      castling_rights: actual.after?.castling_rights,
      attacked_before: actual.before?.attacked || [],
      attacked_after: actual.after?.attacked || [],
    };
  }

  function renderAssessment(assessment) {
    assessmentSection.hidden = false;
    if (assessmentEmpty) {
      assessmentEmpty.hidden = true;
    }
    assessmentActual.textContent =
      `${assessment.actual_move.san} (${assessment.actual_move.uci})`;
    assessmentBest.textContent =
      `${assessment.best_move.san} (${assessment.best_move.uci})`;
    assessmentBestPv.textContent =
      currentLines[0]?.moves?.map((move) => move.san).join(" ") ||
      "—";
    assessmentEvalBefore.textContent = evaluationText(
      assessment.best_evaluation
    );
    assessmentEvalAfter.textContent = assessment.actual_evaluation
      ? evaluationText(assessment.actual_evaluation)
      : terminalText(assessment.terminal) || "—";
    assessmentWinBefore.textContent =
      `${(assessment.win_before_S * 100).toFixed(1)}%`;
    assessmentWinAfter.textContent =
      `${(assessment.win_after_S * 100).toFixed(1)}%`;
    assessmentMateBefore.textContent =
      assessment.mate_before_S === null
        ? "—"
        : `M${assessment.mate_before_S}`;
    assessmentMateAfter.textContent =
      assessment.mate_after_S === null
        ? "—"
        : `M${assessment.mate_after_S}`;
    assessmentKeyBadge.hidden = !assessment.is_key;
    renderFactGroups(
      positionFacts,
      positionFacts,
      positionExactFacts(activePosition?.actual_move),
      activePosition?.actual_move?.indicators || null,
      factText
    );
    assessmentQuality.textContent =
      messages.moveClasses[assessment.move_class] || "";
    assessmentTags.textContent = (assessment.tags || [])
      .map((tag) => messages.tags[tag] || tag)
      .join(" · ");
    assessmentLossPct.textContent =
      `${Number(assessment.loss_pct).toFixed(1)}%`;
    if (assessment.mate_loss) {
      assessmentCpl.textContent = messages.mateLoss;
    } else {
      assessmentCpl.textContent =
        assessment.cpl === null ? "—" : String(assessment.cpl);
    }
    const turningLabel =
      messages.turnings[assessment.turning_level] ||
      assessment.turning_level;
    assessmentTurning.textContent =
      assessment.turning_score === null
        ? turningLabel
        : `${turningLabel} · ${Number(
            assessment.turning_score
          ).toFixed(3)}`;
    assessmentEvidence.textContent = evidenceLabel(
      assessment.metadata?.wdl_status
    );
    assessmentWdl.hidden = !assessment.wdl_before_S;
    assessmentWdlBefore.textContent = formatWdl(assessment.wdl_before_S);
    assessmentWdlAfter.textContent = formatWdl(assessment.wdl_after_S);
    assessmentTurningNote.textContent = messages.possibleDecisive;
    assessmentTurningNote.hidden = !(
      assessment.turning_level === "degraded" &&
      assessment.possible_decisive_turn
    );
    assessmentOnlyLegal.hidden = !assessment.only_legal_move;
    assessmentAfterFen.textContent = assessment.actual_move.fen;
    assessmentOutcome.textContent = terminalText(assessment.terminal);
    assessmentOutcome.hidden = !assessment.terminal;
    assessmentExplain.hidden =
      !assessment.is_key || !credentialFeaturesAvailable;
    explanationGenerate.disabled = stale || !assessment.is_key;
  }

  function positionExplanationPayload() {
    return {
      source: "position",
      schema_version: SCHEMA_VERSION,
      rules_version: RULES_VERSION,
      wdl_status: activeResult?.wdlStatus || null,
      position: activePosition
        ? {
            fen: activePosition.fen,
            side_to_move: activePosition.side_to_move,
            terminal: activePosition.terminal,
            actual_move: activePosition.actual_move,
          }
        : null,
      assessment: activeAssessment,
      best_line: currentLines[0] || null,
      candidate_lines: currentLines,
      engine: activeResult?.engine || null,
    };
  }

  function renderExplanation(explanation, meta) {
    if (!credentialFeaturesAvailable) {
      explanationSection.hidden = true;
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      return;
    }
    if (!activePosition) {
      explanationSection.hidden = true;
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      return;
    }
    explanationSection.hidden = false;
    explanationGenerate.disabled =
      stale || !activeAssessment?.is_key;
    if (explanationKeyHint) {
      explanationKeyHint.hidden =
        !activeAssessment || activeAssessment.is_key;
    }
    if (!explanation) {
      explanationOutput.hidden = true;
      explanationStale.hidden = true;
      return;
    }
    const profile = loadLlmProfile();
    const cache = explanationCacheState(
      positionExplanationPayload(),
      profile,
      meta
    );
    explanationStale.hidden = cache.valid;
    explanationOutput.hidden = !cache.valid;
    if (!cache.valid) {
      return;
    }
    const shown = finalizeExplanation(explanation);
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

  function renderPositionSummary(summary, meta) {
    if (!summary) {
      positionSummaryResult.hidden = true;
      return;
    }
    positionSummaryResult.hidden = false;
    positionSummaryText.textContent = summary.summary;
    positionSummaryUncertainty.textContent = summary.uncertainty;
    positionSummaryRetry.hidden = true;
    const profile = loadLlmProfile();
    positionSummaryStale.hidden =
      !profile ||
      !meta ||
      (profile.language === meta.language && profile.audience === meta.audience);
  }

  function exportProvenance() {
    const profile = loadLlmProfile();
    const meta =
      activeResult?.summaryMeta || activeResult?.explanationMeta || null;
    const timeCapped = activeResult?.engine?.time_capped;
    const cappedKnown = typeof timeCapped === "boolean";
    return {
      engine: root.dataset.engineVersion || "Stockfish 19",
      depth: activeResult?.engine?.depth ?? SEARCH_DEPTH,
      engine_multipv:
        activeResult?.engine?.engine_multipv ??
        Math.max(3, analysisSettings.multipv),
      display_lines:
        activeResult?.engine?.display_multipv ??
        analysisSettings.multipv,
      time_budget_ms: activeResult?.engine?.time_budget_ms,
      reached_depth_min:
        activeResult?.engine?.reached_depth ?? null,
      reached_depth_max:
        activeResult?.engine?.reached_depth ?? null,
      time_capped_count: cappedKnown ? (timeCapped ? 1 : 0) : undefined,
      schema_version: activeResult?.schemaVersion ?? SCHEMA_VERSION,
      rules_version: activeResult?.rulesVersion || RULES_VERSION,
      wdl_status: activeResult?.wdlStatus || null,
      resource: analysisSettings.resource,
      provider:
        meta?.provider || profile?.provider || exportText.not_available,
      model: meta?.model || profile?.model || exportText.not_available,
    };
  }

  function validPositionExplanation() {
    const profile = loadLlmProfile();
    if (!activeResult?.explanation || !activeResult.explanationMeta) {
      return null;
    }
    const cache = explanationCacheState(
      positionExplanationPayload(),
      profile,
      activeResult.explanationMeta
    );
    return cache.valid
      ? finalizeExplanation(activeResult.explanation)
      : null;
  }

  function validPositionSummary() {
    const profile = loadLlmProfile();
    if (
      !activeResult?.summaryExplanation ||
      !activeResult.summaryMeta ||
      !profile
    ) {
      return null;
    }
    return profile.language === activeResult.summaryMeta.language &&
      profile.audience === activeResult.summaryMeta.audience
      ? activeResult.summaryExplanation
      : null;
  }

  function positionAssessmentExport() {
    if (!activeAssessment) return null;
    const evaluation =
      activeAssessment.actual_evaluation ||
      activeAssessment.best_evaluation;
    if (!evaluation) return null;
    return {
      move_class: activeAssessment.move_class,
      tags: activeAssessment.tags || [],
      score_kind: evaluation.kind,
      score_value: evaluation.value,
      cpl: activeAssessment.cpl,
      loss_pct: activeAssessment.loss_pct,
      turning_level: activeAssessment.turning_level,
      mate_loss: activeAssessment.mate_loss,
    };
  }

  function positionComment(includeExplanations) {
    if (!includeExplanations) return null;
    const parts = [];
    const explanation = validPositionExplanation();
    if (explanation) {
      parts.push(`Explanation: ${explanation.summary}`);
      parts.push(
        `Best move rationale: ${explanation.best_move_rationale}`
      );
      parts.push(
        `Missed opportunities: ${explanation.missed_opportunities}`
      );
      parts.push(`Consequences: ${explanation.consequences}`);
      if (explanation.alternatives) {
        parts.push(`Alternatives: ${explanation.alternatives}`);
      }
      parts.push(`Uncertainty: ${explanation.uncertainty}`);
    }
    const summary = validPositionSummary();
    if (summary) {
      parts.push(`Summary: ${summary.summary}`);
      parts.push(`Uncertainty: ${summary.uncertainty}`);
    }
    return parts.length ? parts.join(" | ") : null;
  }

  async function handlePositionPgnExport() {
    if (!activeResult || !activePosition) return;
    const includeExplanations = exportExplanations.checked;
    const lines = activeResult.lines || currentLines;
    const provenance = exportProvenance();
    if (!provenanceComplete(provenance)) {
      exportStatus.textContent = exportText.not_available;
      return;
    }
    try {
      await exportPgn(root.dataset.exportPgnEndpoint, {
        fen: activePosition.fen,
        include_explanations: includeExplanations,
        comment: positionComment(includeExplanations),
        assessment: positionAssessmentExport(),
        schema_version: activeResult.schemaVersion,
        rules_version: activeResult.rulesVersion,
        wdl_status: activeResult.wdlStatus,
        engine_version: provenance.engine,
        depth: provenance.depth,
        engine_multipv: provenance.engine_multipv,
        display_lines: provenance.display_lines,
        time_budget_ms: provenance.time_budget_ms,
        reached_depth_min: provenance.reached_depth_min,
        reached_depth_max: provenance.reached_depth_max,
        time_capped_count: provenance.time_capped_count,
        candidates: lines.map((line) => ({
          rank: line.rank,
          score_kind: line.evaluation.kind,
          score_value: line.evaluation.value,
          moves: line.moves.map((move) => move.uci),
        })),
      });
      exportStatus.textContent = exportText.export_ready;
    } catch (error) {
      exportStatus.textContent = exportText.export_failed;
    }
  }

  function handlePositionMarkdownExport() {
    if (!activeResult || !activePosition) return;
    const includeExplanations = exportExplanations.checked;
    const explanation = includeExplanations
      ? validPositionExplanation()
      : null;
    const result = explanation
      ? { ...activeResult, explanation }
      : { ...activeResult, explanation: null };
    const provenance = exportProvenance();
    if (!provenanceComplete(provenance)) {
      exportStatus.textContent = exportText.not_available;
      return;
    }
    const markdown = buildPositionMarkdown({
      text: exportText,
      assessmentLabels: {
        ...messages.moveClasses,
        normal: root.dataset.labelNormalClass,
        ...messages.tags,
        ...messages.turnings,
      },
      inputFen: activePosition.fen,
      result,
      assessment: activeAssessment,
      summaryExplanation: includeExplanations
        ? validPositionSummary()
        : null,
      includeExplanations,
      provenance,
    });
    downloadText(
      "chessfen-position-analysis.md",
      markdown,
      "text/markdown;charset=utf-8"
    );
    exportStatus.textContent = exportText.export_ready;
  }

  async function ensureLlmProfileUnlocked() {
    const profile = loadLlmProfile();
    if (!profile) {
      positionSummaryStatus.textContent = llmText.configure_profile;
      return null;
    }
    if (!profileRequestReady(profile)) {
      positionSummaryStatus.textContent = llmText.confirm_request;
      return null;
    }
    if (!llmUnlocked()) {
      const unlocked = await unlockLlm(explanationPassphrase.value, profile);
      if (!unlocked.ok) {
        positionSummaryStatus.textContent = llmText.unlock_failed;
        return null;
      }
    }
    return profile;
  }

  async function generatePositionSummary() {
    if (summaryBusy || !activePosition) return;
    if (stale) {
      positionSummaryStatus.textContent = messages.stale;
      return;
    }
    const profile = await ensureLlmProfileUnlocked();
    if (!profile) return;
    summaryBusy = true;
    summaryController = new AbortController();
    positionSummaryConfirm.hidden = true;
    positionSummaryCancel.hidden = false;
    positionSummaryWarning.hidden = false;
    positionSummaryStatus.textContent = uiText.summary_generating;
    try {
      const result = await requestOverallSummary(
        profile,
        {
          fen: activePosition.fen,
          side_to_move: activePosition.side_to_move,
          evaluation: currentLines[0]?.evaluation || null,
          candidate_lines: currentLines,
          assessment: activeAssessment,
          actual_move: activePosition.actual_move,
        },
        summaryController.signal
      );
      if (!result.ok) {
        positionSummaryStatus.textContent = failureMessage(
          result.code,
          result.code === "cancelled"
            ? uiText.summary_cancelled
            : uiText.summary_failed
        );
        positionSummaryConfirm.hidden = false;
        positionSummaryRetry.hidden = false;
        return;
      }
      const meta = {
        language: profile.language,
        audience: profile.audience,
        provider: profile.provider,
        model: profile.model,
      };
      positionSummaryUsage.textContent = usageText(result.usage);
      renderPositionSummary(result.summary, meta);
      if (activeResult) {
        activeResult = {
          ...activeResult,
          summaryExplanation: result.summary,
          summaryMeta: meta,
        };
        await persistPosition("complete", activeResult);
      }
      positionSummaryStatus.textContent = uiText.summary_ready;
    } finally {
      summaryBusy = false;
      summaryController = null;
      positionSummaryCancel.hidden = true;
    }
  }

  function evaluationText(evaluation) {
    if (evaluation.kind !== "mate") {
      return evaluation.text;
    }
    const matingSide = evaluation.value > 0 ? messages.mates.white : messages.mates.black;
    return `${evaluation.text} · ${matingSide}`;
  }

  function renderLines(lines) {
    if (lines.length === 0) {
      throw new EngineError("No Candidate Lines were returned.");
    }
    resetPlayback();
    currentLines = lines;
    evaluationElement.textContent = evaluationText(lines[0].evaluation);
    for (const [index, line] of lines.entries()) {
      const item = document.createElement("li");
      item.className = "candidate-line";
      item.dataset.candidateLine = "";

      const button = document.createElement("button");
      button.type = "button";
      button.className = "candidate-line-button";
      button.dataset.candidateLineButton = "";
      button.dataset.lineIndex = String(index);
      button.setAttribute("aria-pressed", "false");

      const header = document.createElement("span");
      header.className = "candidate-line-header";

      const rank = document.createElement("span");
      rank.className = "candidate-line-rank";
      rank.textContent = `#${line.rank}`;

      const evaluation = document.createElement("span");
      evaluation.className = "candidate-line-evaluation";
      evaluation.textContent = line.evaluation.text;

      const moves = document.createElement("span");
      moves.className = "candidate-line-moves";
      moves.textContent = line.moves.map((move) => move.san).join(" ");

      header.append(rank, evaluation);
      button.append(header, moves);
      item.append(button);
      linesElement.append(item);
    }
    linesSection.hidden = false;
    if (!rootMoveElement.textContent) {
      rootMoveElement.textContent = lines[0].moves[0].uci;
    }
    if (!depthElement.textContent) {
      depthElement.textContent = String(lines[0].depth);
    }
    telemetryElement.hidden = false;
  }

  async function showPlaybackBoard() {
    const token = (playbackToken += 1);
    if (selectedLineIndex === null) {
      return;
    }
    if (playbackStep === 0) {
      boardImage.src = originalBoardUri;
      return;
    }
    const line = currentLines[selectedLineIndex];
    const move = line.moves[playbackStep - 1];
    const cached = boardCache.get(move.fen);
    if (cached) {
      boardImage.src = cached;
      return;
    }
    try {
      const position = await postJson(
        root.dataset.positionEndpoint,
        { fen: move.fen }
      );
      boardCache.set(move.fen, position.board_uri);
      if (token === playbackToken) {
        boardImage.src = position.board_uri;
      }
    } catch (error) {
      if (token === playbackToken) {
        showError(messages.network);
      }
    }
  }

  async function updatePlayback() {
    if (selectedLineIndex === null) {
      return;
    }
    const line = currentLines[selectedLineIndex];
    const currentMove =
      playbackStep > 0 ? line.moves[playbackStep - 1] : null;
    playbackSection.hidden = false;
    if (playbackStep > 0) {
      resultElement.dataset.playback = "true";
    } else {
      delete resultElement.dataset.playback;
    }
    playbackStatus.textContent =
      `#${line.rank} · ${playbackStep}/${line.moves.length}` +
      (currentMove ? ` · ${currentMove.san}` : "");
    playbackPrevious.disabled = playbackStep === 0;
    playbackNext.disabled = playbackStep >= line.moves.length;
    playbackReset.disabled = playbackStep === 0;
    await showPlaybackBoard();
  }

  function selectLine(index) {
    if (index < 0 || index >= currentLines.length) {
      return;
    }
    selectedLineIndex = index;
    playbackStep = 1;
    for (const button of linesElement.querySelectorAll(
      "[data-candidate-line-button]"
    )) {
      button.setAttribute(
        "aria-pressed",
        button.dataset.lineIndex === String(index) ? "true" : "false"
      );
    }
    void updatePlayback();
  }

  async function postJson(url, body, signal = null) {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        credentials: "same-origin",
        signal,
      });
    } catch (error) {
      if (error.name === "AbortError") {
        throw error;
      }
      throw new AnalysisRequestError("network");
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      if (!response.ok) {
        throw new AnalysisRequestError("network");
      }
    }
    if (!response.ok) {
      throw new AnalysisRequestError(payload?.error?.code || "network");
    }
    return payload;
  }

  function stopIfStale(runId) {
    if (runId !== runSequence) {
      return true;
    }
    if (cancellationRequested) {
      setStatus("cancelled");
      return true;
    }
    return false;
  }

  function displayedLines(lines) {
    return lines.slice(0, Math.max(1, analysisSettings.multipv));
  }

  function engineProvenance(result = null) {
    return {
      engine: root.dataset.engineVersion || "Stockfish 19",
      resource: analysisSettings.resource,
      runtime: engineRuntime,
      depth: SEARCH_DEPTH,
      engine_multipv: Math.max(3, analysisSettings.multipv),
      display_multipv: analysisSettings.multipv,
      time_budget_ms: analysisSettings.timeBudget,
      reached_depth: Number.isInteger(result?.depth)
        ? result.depth
        : null,
      time_capped: Boolean(result?.timeCapped),
    };
  }

  async function startRun(
    fen,
    actualMove,
    estimatedOnly = estimatedWdlLocked
  ) {
    const runId = (runSequence += 1);
    cancellationRequested = false;
    if (activeAbort) {
      activeAbort.abort();
    }
    const controller = new AbortController();
    activeAbort = controller;
    clearErrors();
    setBusy(true);
    setStatus("validating");

    try {
      const request = { fen };
      if (actualMove) {
        request.move = actualMove;
      }
      const position = await postJson(
        root.dataset.positionEndpoint,
        request,
        controller.signal
      );
      if (stopIfStale(runId)) {
        return;
      }
      showPosition(position);
      lastRunInput = { fen: position.fen, move: actualMove || "" };
      if (position.terminal) {
        activeResult = {
          schemaVersion: SCHEMA_VERSION,
          rulesVersion: RULES_VERSION,
          position,
          lines: [],
          assessment: null,
          wdlStatus: null,
          engine: engineProvenance(),
          explanation: null,
          explanationMeta: null,
          summaryExplanation: null,
          summaryMeta: null,
          telemetry: null,
        };
        await persistPosition("complete", activeResult);
        setStale(false);
        return;
      }
      await persistPosition("incomplete");

      setStatus("preparing");
      const beforeResult = await engine.analyze(position.fen);
      if (stopIfStale(runId)) {
        return;
      }
      if (beforeResult.cancelled) {
        setStatus("cancelled");
        return;
      }
      updateTelemetry(beforeResult);

      if (position.actual_move) {
        let afterResult = null;
        if (!position.actual_move.terminal) {
          setStatus("analyzing-move");
          afterResult = await engine.analyze(
            position.actual_move.after_fen
          );
          if (stopIfStale(runId)) {
            return;
          }
          if (afterResult.cancelled) {
            setStatus("cancelled");
            return;
          }
        }
        const wdlStatus = lineSetsWdlStatus([
          beforeResult.lines,
          afterResult ? afterResult.lines : [],
        ]);
        const nativeEvidence = wdlStatus === "native" && !estimatedOnly;
        if (!nativeEvidence && !estimatedOnly) {
          estimatedWdlLocked = true;
          startRun(fen, actualMove, true);
          return;
        }
        if (!nativeEvidence) {
          setWorkspaceStatus(uiText.estimated_wdl_fallback, false);
        }
        const assessed = await postJson(
          root.dataset.assessEndpoint,
          {
            fen: position.fen,
            move: position.actual_move.uci,
            time_budget_ms: analysisSettings.timeBudget,
            lines: nativeEvidence
              ? beforeResult.lines
              : withoutWdl(beforeResult.lines),
            after_lines:
              nativeEvidence && afterResult
                ? afterResult.lines
                : afterResult
                  ? withoutWdl(afterResult.lines)
                  : [],
          },
          controller.signal
        );
        if (stopIfStale(runId)) {
          return;
        }
        const visibleLines = displayedLines(assessed.lines);
        const engineEvidence = engineProvenance(beforeResult);
        activeAssessment = assessed.assessment;
        activeResult = {
          schemaVersion: SCHEMA_VERSION,
          rulesVersion: RULES_VERSION,
          position,
          lines: visibleLines,
          assessment: assessed.assessment,
          wdlStatus: assessed.wdl_status,
          engine: engineEvidence,
          explanation: null,
          explanationMeta: null,
          telemetry: {
            depth: beforeResult.depth,
            nps: beforeResult.nps,
            rootMove: beforeResult.rootMove,
          },
        };
        renderLines(visibleLines);
        renderPositionProvenance(assessed.wdl_status, engineEvidence);
        renderAssessment(assessed.assessment);
        await persistPosition("complete", activeResult);
        explanationSection.hidden = !credentialFeaturesAvailable;
        renderExplanation(null, null);
      } else {
        const wdlStatus = lineWdlStatus(beforeResult.lines);
        const nativeEvidence = wdlStatus === "native" && !estimatedOnly;
        if (!nativeEvidence && !estimatedOnly) {
          estimatedWdlLocked = true;
          startRun(fen, actualMove, true);
          return;
        }
        if (!nativeEvidence) {
          setWorkspaceStatus(uiText.estimated_wdl_fallback, false);
        }
        const normalized = await postJson(
          root.dataset.linesEndpoint,
          {
            fen: position.fen,
            lines: nativeEvidence
              ? beforeResult.lines
              : withoutWdl(beforeResult.lines),
          },
          controller.signal
        );
        if (stopIfStale(runId)) {
          return;
        }
        const visibleLines = displayedLines(normalized.lines);
        const engineEvidence = engineProvenance(beforeResult);
        activeResult = {
          schemaVersion: SCHEMA_VERSION,
          rulesVersion: RULES_VERSION,
          position,
          lines: visibleLines,
          assessment: null,
          wdlStatus: normalized.wdl_status,
          engine: engineEvidence,
          explanation: null,
          explanationMeta: null,
          telemetry: {
            depth: beforeResult.depth,
            nps: beforeResult.nps,
            rootMove: beforeResult.rootMove,
          },
        };
        renderLines(visibleLines);
        renderPositionProvenance(
          normalized.wdl_status,
          engineEvidence
        );
        await persistPosition("complete", activeResult);
        explanationSection.hidden = !credentialFeaturesAvailable;
        renderExplanation(null, null);
      }
      setStatus("complete");
    } catch (error) {
      if (runId !== runSequence) {
        return;
      }
      if (error.name === "AbortError" || cancellationRequested) {
        setStatus("cancelled");
        return;
      }
      if (
        error instanceof AnalysisRequestError &&
        error.code === "invalid_move"
      ) {
        showMoveError(messages.errors.invalid_move);
        setStatus("ready");
        return;
      }
      if (error instanceof AnalysisRequestError) {
        showError(messages.errors[error.code] || messages.network);
        setStatus("ready");
      } else {
        showError(messages.engine);
        setStatus("stopped");
      }
    } finally {
      if (runId === runSequence) {
        activeAbort = null;
        setBusy(false);
      }
    }
  }

  async function cancelCurrentRun() {
    if (!busy) {
      return;
    }
    cancellationRequested = true;
    setStatus("stopping");
    if (activeAbort) {
      activeAbort.abort();
    }
    if (engine.busy) {
      try {
        await engine.cancel();
      } catch (error) {
        /* The active run surfaces the engine failure. */
      }
    }
  }

  async function restartCurrentRun() {
    if (!activePosition) {
      return;
    }
    if (!window.confirm(uiText.restart_position_confirm)) {
      return;
    }
    const fen = activePosition.fen;
    const actualMove = activePosition.actual_move
      ? activePosition.actual_move.uci
      : null;
    runSequence += 1;
    if (activeAbort) {
      activeAbort.abort();
    }
    if (engine.busy) {
      setStatus("restarting");
      try {
        await engine.cancel();
      } catch (error) {
        /* A failed old Worker is rebuilt by the new run. */
      }
    }
    estimatedWdlLocked = false;
    await startRun(fen, actualMove);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fen = fenInput.value.trim();
    if (!fen) {
      fenInput.reportValidity();
      return;
    }
    const move = moveInput.value.trim();
    if (
      lastRunInput &&
      (lastRunInput.fen !== fen || lastRunInput.move !== move) &&
      !window.confirm(uiText.replace_input_confirm)
    ) {
      return;
    }
    estimatedWdlLocked = false;
    startRun(fen, move);
  });

  cancelButton.addEventListener("click", () => {
    cancelCurrentRun();
  });

  restartButton.addEventListener("click", () => {
    restartCurrentRun();
  });

  linesElement.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) {
      return;
    }
    const button = event.target.closest("[data-candidate-line-button]");
    if (!button) {
      return;
    }
    selectLine(Number.parseInt(button.dataset.lineIndex || "", 10));
  });

  playbackPrevious.addEventListener("click", () => {
    if (selectedLineIndex === null || playbackStep <= 0) {
      return;
    }
    playbackStep -= 1;
    void updatePlayback();
  });

  playbackNext.addEventListener("click", () => {
    if (selectedLineIndex === null) {
      return;
    }
    const line = currentLines[selectedLineIndex];
    playbackStep = Math.min(playbackStep + 1, line.moves.length);
    void updatePlayback();
  });

  playbackReset.addEventListener("click", () => {
    if (selectedLineIndex === null) {
      return;
    }
    playbackStep = 0;
    void updatePlayback();
  });

  const llmText = readMessages("llm-message");
  const failureMessage = (code, fallback) =>
    llmFailureMessage(code, llmText) || fallback;
  let explanationBusy = false;
  window.addEventListener("chessfen:llm-lock", () => {
    explanationStatus.textContent = llmText.locked_timeout;
  });
  assessmentExplain?.addEventListener("click", () => {
    root
      .querySelector(
        '[data-analysis-tablist] [data-tab-name="explanations"]'
      )
      ?.click();
    explanationGenerate?.focus();
  });

  function finalizeExplanation(explanation) {
    return finalizeNoOmission(
      explanation,
      activeAssessment?.actual_move?.uci,
      activeAssessment?.best_move?.uci,
      uiText.no_engine_omission
    );
  }

  root.querySelector("[data-explanation-generate]")?.addEventListener(
    "click",
    async () => {
      if (explanationBusy) return;
      if (stale) {
        explanationStatus.textContent = messages.stale;
        return;
      }
      if (!activeAssessment?.is_key) {
        explanationStatus.textContent = uiText.key_only_explanation;
        return;
      }
      explanationBusy = true;
      try {
        const profile = loadLlmProfile();
        if (!profile) {
          explanationStatus.textContent = llmText.configure_profile;
          return;
        }
        if (!profileRequestReady(profile)) {
          explanationStatus.textContent = llmText.confirm_request;
          return;
        }
        if (!llmUnlocked()) {
          const unlocked = await unlockLlm(
            explanationPassphrase.value,
            profile
          );
          if (!unlocked.ok) {
            explanationStatus.textContent = llmText.unlock_failed;
            return;
          }
        }
        explanationStatus.textContent = llmText.generating;
        const payload = positionExplanationPayload();
        const result = await requestExplanation(profile, payload);
        if (!result.ok) {
          explanationStatus.textContent = failureMessage(
            result.code,
            result.code === "provider_error"
              ? uiText.provider_rejected
              : uiText.explanation_failed_generic
          );
          return;
        }
        const meta = {
          language: profile.language,
          audience: profile.audience,
          provider: profile.provider,
          model: profile.model,
          fingerprint: explanationFingerprint(payload, profile),
        };
        const explanation = result.explanation;
        renderExplanation(explanation, meta);
        if (activeResult) {
          activeResult = {
            ...activeResult,
            explanation,
            explanationMeta: meta,
          };
          await persistPosition("complete", activeResult);
        }
        explanationUsage.textContent = usageText(result.usage);
        explanationStatus.textContent = llmText.explanation_ready;
      } catch (error) {
        explanationStatus.textContent = uiText.explanation_failed_generic;
      } finally {
        explanationBusy = false;
      }
    }
  );
  root.querySelector("[data-explanation-lock]")?.addEventListener("click", () => {
    lockLlm();
    explanationStatus.textContent = llmText.locked;
  });

  positionSummaryPreview?.addEventListener("click", () => {
    positionSummaryPlan.textContent =
      uiText.position_summary_plan;
    positionSummaryConfirm.hidden = false;
    positionSummaryStatus.textContent =
      uiText.summary_plan;
  });
  positionSummaryConfirm?.addEventListener("click", generatePositionSummary);
  positionSummaryRetry?.addEventListener("click", generatePositionSummary);
  positionSummaryCancel?.addEventListener("click", () => {
    summaryController?.abort();
    positionSummaryStatus.textContent =
      uiText.summary_cancelling;
    positionSummaryWarning.hidden = false;
  });
  exportPgnButton?.addEventListener("click", handlePositionPgnExport);
  exportMarkdownButton?.addEventListener(
    "click",
    handlePositionMarkdownExport
  );

  void restorePositionWorkspace();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeAnalysis);
} else {
  initializeAnalysis();
}

export { EngineSupervisor };
