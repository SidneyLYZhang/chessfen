# Analysis release verification

Date: 2026-12-02
Scope: Unified Analysis workspace, schema v2 assessments, exports,
interaction time budgets, settings, LLM Providers, release regressions, and
verification limits.

## Automated gates

- `uv run pytest -q`: 377 passed (final integrated suite for #43 review fixes).
- `uv run mypy`: src, tests, and scripts; no issues.
- JavaScript syntax checks: `node --check` on all changed ES modules.
- CI installs and exercises Chromium, Firefox, and WebKit Playwright runtimes.
- Existing unit, shell, brand, public API, PGN, Rendering, Recognition, Admin, and
  Docker/static smoke gates remain part of CI.
- Focused export tests cover schema/rule mismatch rejection, omitted
  provenance and explicit nulls rendered honestly (Unlimited only for an
  explicit null time budget), Normal badge omission, standard NAGs, native and
  estimated Markdown provenance, Key Ply details, Explanation privacy, and
  three-language downloads.

## Schema v2 assessment and evidence

- Analysis responses and both PGN export requests declare
  `schema_version: 2` and `rules_version: wdl-2026-11-27`; stale schema/rule
  payloads are rejected.
- Primary Move Assessment is `Normal`, `Inaccuracy`, `Mistake`, or `Blunder`.
  `Best`, `Great`, and `Miss` are optional tags; `Normal` produces no PGN
  quality badge, and no compatibility adapter restores the old seven classes.
- `Great` requires Best plus at least a 10-point win-probability gap over the
  second candidate. `Miss` is available only in Game Analysis, when the previous
  opponent Ply was a Mistake or Blunder and the current loss is at least 10
  points; standalone Position Analysis never infers Miss.
- Native Stockfish WDL is used only when the whole run is native. If it is
  unavailable, the run uses the documented win-probability fallback, marks
  evidence as `Estimated`, reports `Degraded` Turning Points, exposes the
  possible-decisive 15-point rule, and avoids fabricated draw probability or a
  three-component Turning Point score. Estimated runs strip native WDL from the
  cached and re-normalized Candidate Lines before selecting a Ply or generating
  an Explanation, so native and estimated evidence are never mixed.
- Primary classification uses the unrounded loss with floating-point noise
  snapped at six decimals; the one-decimal `loss_pct` remains display data.
  A sole legal move keeps its real `win_after_S` component while forcing
  `loss_pct` to zero and emitting Normal + Best.
- Position Reached depth and Time-capped describe the root search that produced
  the displayed Candidate Lines. The follow-up actual-move search is not merged
  into that root provenance.
- A Game search summary aggregates every searched Position, including the
  initial Position and each non-terminal Position after a Ply, rather than only
  the assessed Plies. A 60-Ply benchmark without a terminal final Position
  therefore reports 61 searched Positions. A terminal Position that skipped
  search reports no Reached depth, Time-capped state, or time budget in
  Position exports.
- PGN comments retain `[%eval ...]`, `[%cpl ...]`, and standard NAGs while adding
  Move class, tags, Turning Point, win-rate loss, mate-loss diagnostics, and the
  detailed Explanation when enabled.
- Position PGN writes the deterministic Move Assessment, tags, Turning Point,
  CPL, win-rate loss, and mate-loss diagnostics to the root comment even when
  generated Explanations are omitted.
- PGN and Markdown downloads include engine version, depth ceiling, time
  budget, reached-depth provenance, Time-capped state, engine MultiPV,
  displayed Candidate Lines, WDL source, schema, and rules. Markdown also
  includes Key Ply details and the complete detailed Explanation contract.

## Unified workspace and Stale behavior

- `/analysis` exposes Position and Game sources with separate input drafts and
  exactly one current result carrying a visible source label.
- Editing a draft away from the analyzed input marks the displayed result
  Stale; it remains readable but cannot generate new Explanations or summaries
  until reanalyzed.
- Restoring a workspace never mixes a saved result with different engine/WDL
  settings. Incompatible results are discarded while drafts and compatible
  presentation settings are preserved.
- Explanations whose cache fingerprint no longer matches the source, actual
  move, deterministic facts, schema/rules, engine/WDL configuration,
  Provider/model, presentation, or Prompt version are excluded from the UI and
  from PGN/Markdown exports.

## Detailed Explanations

- Every Key Ply detail view exposes an explicit Explanation action and shows
  deterministic before/after Evaluation, WDL or win probability, mate state,
  Candidate Lines, and structured facts. Non-Key Plies and Stale results cannot
  generate prose.
- Valid responses require concise Summary, Best move rationale, Missed
  opportunities, Consequences, and Uncertainty; Alternatives is optional and
  grounded in supplied candidates. When the actual move equals Best, the
  displayed Missed opportunities field is replaced with the localized
  deterministic no-engine-omission statement, regardless of Provider prose.
- Provider consent, credential unlocking, Reasoning dialects, cancellation,
  localized statuses, and token usage remain intact. Raw Provider reasoning is
  discarded and never stored or exported.

## Localization

- Critical Analysis workbench, settings, provider, export controls, and downloaded
  Markdown reports are checked in Chinese, English, and German.
- Dynamic statuses, batch plans, token usage, workspace confirmations, and
  credential summaries are read from localized message catalogs instead of
  hardcoded English.
- PGN annotations use portable English quality comments plus standard NAGs so
  external chess tools can interpret them consistently.
- Export download tests run in all three UI languages.

## Accessibility and responsive layout

Automated checks cover:

- one level-one heading on the Analysis, settings, and Game pages plus labelled
  critical controls, including the Time budget per Position selector;
- keyboard-visible focus using the shared `:focus-visible` outline;
- `role="status"` and `aria-live="polite"` engine status updates;
- accessible workbench tabs (`role="tablist"`, roving `tabindex`, Arrow/Home/End
  keys, labelled `tabpanel`s) for Plies, Candidate Lines, and Explanations;
- the Evaluation graph as an accessible group with labelled per-Ply hit targets;
- keyboard activation of Game Analysis, text Move Assessment/tag badges plus
  Evaluation in addition to color;
- no horizontal page overflow at a 390×844 mobile viewport in English,
  Chinese, and German;
- once Analysis results exist, the mobile single-column order is board-first,
  before the source panel.

These checks do not replace a formal assistive-technology audit. No screen-reader
release check is claimed here.

## Browser compatibility

| Browser | Position smoke: analyze + export | Game smoke: analyze + export | Download | Status |
| --- | --- | --- | --- | --- |
| Chromium 159.0.8154.6 (Playwright) | Pass | Pass | Pass | Pass |
| Firefox 159.0 (Playwright) | Pass | Pass | Pass | Pass |
| WebKit 27.2 (Playwright) | Pass | Pass | Pass | Pass |
| Current stable Chrome | Not separately automated | Not separately automated | Not separately automated | Playwright Chromium is the proxy |
| Mobile Safari | Not available | Not available | Not available | Explicit external blocker |

## Provider compatibility

| Provider | Sanitized/browser tests | Real low-cost browser check | Claim |
| --- | --- | --- | --- |
| OpenAI | Pass | Not run: no real key in this environment/CI | Normal preset, fixture-verified only; `max` resolves to the highest documented reasoning effort, GPT-5.1 disables Reasoning with an explicit `none`, mandatory-reasoning Models force it on, and unverified Models are blocked before generation |
| OpenRouter | Pass | Not run: no real key | Normal preset, fixture-verified only |
| DeepSeek | Pass | Not run: no real key | Browser-direct unverified |
| Kimi China | Pass | Not run: no real key | Browser-direct unverified |
| Kimi International | Pass | Not run: no real key | Browser-direct unverified |
| Custom Provider | Pass against a real local HTTPS cross-origin fixture | Local only | Unknown external endpoints remain Visitor responsibility |

No real credential enters CI. No ChessFEN server LLM proxy exists. DeepSeek and
Kimi retain the in-product unverified label.

## Structured facts

python-chess supplies before/after Full FEN, SAN/UCI, material and castling-rights
changes, legal-move counts, and attacked pieces. Candidate Lines carry ordered
tactical events (Ply, SAN, capture, en passant, promotion, castling, check,
checkmate) and are normalized before Game batch requests, so LLM prompts receive
the same enriched lines as the workbench. Doubled, isolated, and passed pawns,
open files, king-zone attackers, and their per-Ply changes remain explicitly
labelled heuristic indicators; none of these replace engine Evaluation or
Candidate Lines.

## Workspace and export integrity

- The PGN page post requires a same-origin Origin header and rejects
  cross-origin form posts.
- Game Markdown Candidate Lines are normalized server-side before export, so
  exported lines contain SAN, Evaluation, and tactical events rather than raw
  engine fields.
- Start over existing Game results and Restart both require confirmation;
  workspace restore and discard are available on the Game page, and the Position
  page exposes a discard control for its saved workspace.
- LLM batch generation is non-reentrant: Preview is disabled while a batch runs,
  and Start/Continue are blocked until it finishes.

## Privacy and credential boundary

- Browser network tests confirm Provider requests go only to the confirmed
  HTTPS Base URL and not to ChessFEN same-origin routes.
- Browser regressions cover Unlimited cancellation, budget-bound Explanation
  fingerprints, in-session Game result invalidation after an engine-setting
  change, and discarding an old Game Workspace result that lacks a time budget
  while preserving its PGN draft.
- Ciphertext-at-rest inspection confirms plaintext API keys are absent from
  localStorage, IndexedDB, Workspace data, console output, and downloads.
- Raw reasoning is discarded and is absent from pages, Workspace records, PGN,
  and Markdown exports.
- Changing a Provider, Kimi region, or Custom endpoint invalidates the previous
  consent and credential binding.

## UI and static assets

- Settings and Game analysis are in the primary navigation; the home page has a
  fourth tool card for Game analysis.
- Provider-specific fields (Kimi region, Custom dialect/token field) are hidden
  unless selected. `[hidden]` is enforced globally with `display: none`.
- API Key entry can test a connection or fetch models without saving. Saving a
  new key encrypts it and unlocks it for the current tab; the credential panel
  shows unstored/locked/unlocked state and explains when a passphrase is needed.
- Engine setting changes on the Position workbench apply without a page reload;
  they invalidate displayed results and keep the input.
- Static assets send `Cache-Control: no-cache` with `ETag`/`Last-Modified`.
  A `304 Not Modified` is conditional revalidation of unchanged CSS/JS, not a
  page reload or failure; a test asserts the 200→304 transition.

## Settings CSP

The settings page uses a narrower CSP than the Analysis document: no
`wasm-unsafe-eval` and no `worker-src`, while retaining `connect-src` for direct
Provider calls.

## Performance

Current default: depth-16 ceiling, per-Position 2000 ms budget, engine MultiPV
three, displayed Candidate Lines three.

Required accepted scenario: ordinary four-core desktop, current stable Chrome,
multithreaded lite, depth-16 ceiling, per-Position 2000 ms budget, 60-Ply Game,
under 150 seconds.

Matrix measured on 2026-12-02 with Playwright Chromium 159.0.8154.6 on Windows
AMD64: 24 logical CPUs, `navigator.hardwareConcurrency = 24`, engine capped at
four threads, `crossOriginIsolated: true`, 60 Plies (61 searched Positions):

| Scenario | Budget | Elapsed | Reached depth | Time-capped Positions | 150 s target |
| --- | ---: | ---: | ---: | ---: | --- |
| depth 16 default | 2000 ms | **104.72 s** | 9–16 | 45/61 | **Met** |
| depth 16 comparison | Unlimited | 821.52 s | 16 | 0/61 | Not applicable |
| depth 18 comparison | 2000 ms | 111.89 s | 8–18 | 43/61 | Not applicable |

- The default meets the 150-second reference target on the available host. The
  documented ordinary four-core desktop and a separately installed stable
  Chrome were not available; the host difference is recorded rather than
  claiming reference-hardware validation.
- Multithreaded lite is enabled on isolated Analysis documents and verified by
  a real Emscripten pthread handshake and search.
- Depth-16 Unlimited reaches depth 16 on every assessed Ply and never reports a
  time cap, but takes 821.52 seconds in this scenario. The 150-second target
  applies only to the default budget.
- The depth-18 comparison is a benchmark-only module override; production
  Analysis remains on the depth-16 ceiling. Its reached-depth figures come from
  raw client engine state; shipped server metadata clamps recorded depth to the
  production 16 ceiling, so the depth-18 row is comparison-only.
- Historical measurements are not directly comparable: the retired 2026-11-26
  `standard` preset capped each search with `movetime 2000` (107.41 s), while
  the 2026-12-01 uncapped depth-18 run took 597.63 s. Both are superseded by
  the matrix above.
- Cancellation measurement from the default run, using an in-page
  MutationObserver:
  - UI "Stopping…" feedback after the cancel action: **5.1 ms** (target 500 ms).
  - Cancelled state after stop: **5.37 ms** (target ordinarily 2 seconds).

Command:

```sh
uv run python scripts/benchmark_analysis.py --plies 60 --timeout 900 --matrix
```

Scope limits: adaptive hardware depth, engine-build optimization, and
total-Game budgets are not implemented.

## Unmet external checks / blockers

1. Real low-cost OpenAI, OpenRouter, DeepSeek, and both Kimi regional checks were
   not performed because no real credentials are available in this environment
   and real keys must not enter CI. DeepSeek/Kimi remain labelled unverified.
2. Mobile Safari release verification was not performed.
3. A formal screen-reader/assistive-technology audit was not performed; only the
   automated accessibility checks listed above are claimed.
4. A locally installed current stable Chrome release was not separately tested;
   Playwright Chromium is the automated proxy.
5. Docker/static smoke tests were not run locally because Docker is unavailable in
   this environment; the existing CI Docker job remains the release gate.
6. Firefox/WebKit coverage is a primary smoke path, not the full Chromium suite;
   cancellation, Provider dialects, recovery, accessibility, and all locales are
   not repeated per engine. Mobile Safari is the external blocker for that engine
   family.
7. The benchmark host exposes 24 logical CPUs with the engine capped at four
   threads; the documented ordinary four-core desktop and a separately installed
   stable Chrome were not available for comparison.
