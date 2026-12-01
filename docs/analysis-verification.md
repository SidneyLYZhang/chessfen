# Analysis release verification

Date: 2026-12-01
Scope: Unified Analysis workspace, schema v2 assessments, exports, settings,
LLM Providers, release regressions, and verification limits.

## Automated gates

- `uv run pytest -q`: 374 passed (final integrated suite for #44).
- `uv run mypy`: src, tests, and scripts; no issues.
- JavaScript syntax checks: `node --check` on all changed ES modules.
- CI installs and exercises Chromium, Firefox, and WebKit Playwright runtimes.
- Existing unit, shell, brand, public API, PGN, Rendering, Recognition, Admin, and
  Docker/static smoke gates remain part of CI.
- Focused export tests cover schema/rule mismatch rejection, Normal badge
  omission, standard NAGs, native and estimated Markdown provenance, Key Ply
  details, Explanation privacy, and three-language downloads.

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
- PGN comments retain `[%eval ...]`, `[%cpl ...]`, and standard NAGs while adding
  Move class, tags, Turning Point, win-rate loss, mate-loss diagnostics, and the
  detailed Explanation when enabled.
- Position PGN writes the deterministic Move Assessment, tags, Turning Point,
  CPL, win-rate loss, and mate-loss diagnostics to the root comment even when
  generated Explanations are omitted.
- PGN and Markdown downloads include engine version, fixed depth, engine
  MultiPV, displayed Candidate Lines, WDL source, schema, and rules. Markdown
  also includes Key Ply details and the complete detailed Explanation contract.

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
  critical controls;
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

Current default from #44: depth-16 ceiling with a per-Position 2000 ms budget.
The 2026-12-01 result below is the superseded uncapped depth-18 measurement; #46
will replace it with the depth-16 budget matrix.

Required accepted scenario: ordinary four-core desktop, current stable Chrome,
multithreaded lite, fixed depth 18, engine MultiPV three, 60-Ply Game, under 150
seconds.

- Multithreaded lite is enabled on isolated Analysis documents and verified by
  a real Emscripten pthread handshake and search.
- The retired 2026-11-26 `standard` preset capped each search with
  `movetime 2000`; its 107.41-second result is retained only as history and is
  not directly comparable to the current fixed-depth run without `movetime`.
- Multithreaded 60-Ply measurement on 2026-12-01:
  - Browser: Playwright Chromium 159.0.8154.6.
  - Platform: Windows AMD64, 24 logical CPUs; `crossOriginIsolated: true`;
    lite engine configured with four threads.
  - Runtime label: `multithreaded · depth 18`.
  - Fixed depth 18, engine MultiPV three, displayed Candidate Lines three,
    no `movetime` cap.
  - Elapsed analysis time: **597.63 seconds**.
  - Target status: **NOT MET** on this host. The documented 150-second
    reference target was measured under the retired 2000 ms `movetime` cap and
    is not achievable here with uncapped fixed depth 18. The exact documented
    ordinary four-core desktop hardware was also unavailable; this host exposes
    24 logical CPUs and the engine is capped at four threads.
- Cancellation measurement from the same run, using an in-page MutationObserver:
  - UI "Stopping…" feedback after the cancel action: **0.99 ms** (target 500 ms).
  - Engine stop to cancelled state: **1.61 ms** (target ordinarily 2 seconds).

Command:

```sh
uv run python scripts/benchmark_analysis.py --plies 60 --timeout 900
```

## Known performance gap

The fixed-depth 60-Ply run on 2026-12-01 completed in **597.63 seconds**,
missing the documented 150-second reference target. The earlier 107.41-second
measurement used the retired `standard` preset's 2000 ms `movetime` cap, while
the accepted schema v2 configuration now requires uncapped `depth 18` searches.
No depth or `movetime` compromise was applied in this ticket; the gap is
recorded for owner decision.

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
