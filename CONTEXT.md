# ChessFEN

ChessFEN converts between chess board images, PGN games, and FEN positions, renders positions back to board images, and analyzes Games and Positions. This glossary pins the canonical vocabulary for code and issues; user-facing labels are localized in Chinese, English, and German.

## Chess encodings

**FEN**:
Forsyth–Edwards Notation, the standard string encoding of a chess Position. Always qualify which form you mean: Placement or Full FEN.
_Avoid_: bare "FEN" when only the placement is meant

**Placement**:
The first field of a FEN string: eight ranks of piece letters separated by `/`, describing only where pieces stand. The output of Recognition.
_Avoid_: "board string", unqualified "FEN"

**Full FEN**:
All six FEN fields: placement, side-to-move, castling rights, en passant target, halfmove clock, and fullmove number. The output of PGN navigation and the input to Rendering.
_Avoid_: "complete FEN", "full position string"

**Position**:
A chess board state, identified by a Placement plus the metadata carried in a Full FEN.
_Avoid_: "setup", "arrangement"

**Ply**:
One half-move: a single move by one side. "After White's Nth move" is ply 2N−1; "after Black's Nth move" is ply 2N. Ply 0 is the initial position.
_Avoid_: "move" (a full move is two plies), "step", "turn"

**Game**:
One chess game within a PGN document, with its own metadata and move list.
_Avoid_: "match", "round"

**Mainline**:
The principal move sequence of a Game, excluding any variations.
_Avoid_: "variation" (variations are explicitly not followed)

**PGN**:
Portable Game Notation, a text format recording one or more Games with moves and metadata.
_Avoid_: "game file" (ambiguous)

## Analysis

**Analysis**:
The assessment of one Game's Mainline or one Position, comprising engine-backed Evaluations, WDL distributions, Move Assessments, Candidate Lines, Turning Points, and optional Explanations.
_Avoid_: "recognition", "rendering", unqualified "review"

**Game Analysis**:
Analysis of every Ply by both sides in one selected Game's Mainline; branch variations are outside its scope.
_Avoid_: "PGN analysis" when the input contains multiple Games or branch variations

**Position Analysis**:
Analysis of the side to move in one legal Position described by a Full FEN, optionally including a Move Assessment for a supplied actual move.
_Avoid_: "last-move analysis" from a Full FEN alone

**Evaluation**:
An engine's centipawn or mate score for a Position, normalized to White's perspective: positive favors White and negative favors Black. Mate scores remain distinct from centipawn scores.
_Avoid_: unqualified "score", side-to-move sign conventions, "advantage" without naming the favored side

**Mover-perspective assessment fields**:
The `_S` suffixed cp, mate, and win values inside a Move Assessment are expressed from the perspective of the side that made the actual Ply, so classification and Turning Point comparisons use the mover's results. They do not replace the White-perspective public Evaluation or the separately stored WDL arrays.
_Avoid_: presenting `_S` values as public Evaluation, mixing their sign convention with White-perspective display fields

**Win-Draw-Loss (WDL)**:
The engine's estimated probabilities of Win, Draw, and Loss for the side to move. Native WDL and WDL estimated from Evaluation during fallback remain distinguishable.
_Avoid_: treating win probability alone as the full result distribution, mixing side-to-move perspectives

**Move Assessment**:
The deterministic quality classification of an actual Ply by comparing its post-move WDL with the best available alternative from the same Position. Its primary classes are `Normal`, `Inaccuracy`, `Mistake`, and `Blunder`; `Best` is a separate tag.
_Avoid_: "LLM rating", "opinion", using CPL bands as the primary classification

**Move quality**:
The canonical Move Assessment classes: `Normal`, `Inaccuracy`, `Mistake`, and `Blunder`. Normal is the default unlabelled state. `Best` identifies an actual Ply equal to the engine's best candidate and does not replace the primary class.
_Avoid_: unqualified "good move" or "bad move", "Excellent" or "Good" as parallel primary classes

**Great**:
An optional Analysis tag for a Best Ply in Game Analysis or Position Analysis with a supplied actual move, whose second-ranked Candidate Line loses at least ten percentage points of win probability relative to the best line.
_Avoid_: "unique best" without a measured gap, treating Great as a primary Move Assessment class

**Miss**:
An optional Game Analysis tag for an actual Ply that follows an opponent Mistake or Blunder but itself loses at least ten percentage points of win probability.
_Avoid_: applying Miss to a standalone Position without predecessor history, treating Miss as a primary Move Assessment class

**Win-rate loss**:
The non-negative difference, in percentage points, between the mover's win probability after the best alternative and after the actual Ply. Classification uses the unrounded value with floating-point noise snapped at six decimals; the displayed one-decimal percentage is presentation data. A sole legal move forces this value to zero and Normal + Best while preserving the real mover-perspective win components.
_Avoid_: centipawn loss, raw Evaluation difference without normalizing perspective, reusing rounded display loss for threshold decisions

**Centipawn Loss (CPL)**:
The non-negative centipawn difference between the best alternative and the actual Ply from the mover's perspective; mate scores require a separate mate-aware comparison. CPL remains a diagnostic metric, not the primary Move Assessment threshold.
_Avoid_: raw Evaluation difference without normalizing perspective

**Candidate Line**:
One ranked engine alternative from a Position, containing its proposed first Ply and the Principal Variation that follows it.
_Avoid_: "best move" when referring to an entire sequence

**Principal Variation (PV)**:
The engine's predicted best sequence of Plies after a chosen initial Ply.
_Avoid_: "mainline" (reserved for the recorded Game), "future moves"

**MultiPV**:
The number of ranked Candidate Lines the engine computes for an analyzed Position, with a minimum of three so Best, Great, and second-best comparisons remain available.
_Avoid_: "depth", "number of moves", using it for the Visitor's Candidate Line display count

**Candidate Line display count**:
The Visitor-selected number of Candidate Lines rendered in the Analysis workspace. It is independent of the engine's MultiPV and never below one.
_Avoid_: "engine strength", "MultiPV"

**Time budget**:
The optional maximum search time the Visitor grants each Position or Game Ply. A finite budget and the depth ceiling stop the engine at whichever is reached first; Unlimited removes the time limit while retaining the depth ceiling.
_Avoid_: "movetime" as a user-facing concept, applying one budget to the whole Game

**Reached depth**:
The deepest completed search depth recorded for a Position, used to distinguish a search that reached the depth ceiling from one stopped earlier by the time budget. A Position result with an actual move reports the root search that produced its displayed Candidate Lines; the follow-up actual-move search is not merged into that value.
_Avoid_: treating the configured depth ceiling as proof that search completed to that depth, taking the minimum or maximum across separately searched Positions

**Time-capped**:
The provenance state of a result whose finite time budget stopped search before the configured depth ceiling. Unlimited searches and searches that reach the ceiling are not Time-capped. A Position result reports the state of its root search, matching its Reached depth.
_Avoid_: "incomplete" without the budget cause, "degraded" (reserved for estimated Turning Point evidence)

**Game search summary**:
The aggregate Reached-depth range and Time-capped Position count across all searched Positions in a Game. It deliberately spans multiple Position searches and is only reported at Game level.
_Avoid_: treating a Game search summary as one Position's Reached depth, using it as a substitute for per-Ply metadata

**Key Ply**:
A Ply that is either a Mistake, a Blunder, a Light, Significant, or Decisive Turning Point, or an estimated-WDL Ply with a possible decisive change. Key Ply is a navigation and Explanation selection concept, not an additional Move Assessment class.
_Avoid_: "interesting move" without selection criteria, treating every Key Ply as a Turning Point

**Turning Point**:
A Ply whose before-and-after WDL distribution and Evaluation change satisfy defined thresholds, or whose mate status changes. Native levels are `Non-turning`, `Light`, `Significant`, and `Decisive`; estimated WDL reports `Degraded` plus a possible-decisive flag. It is independent of Move quality.
_Avoid_: unqualified "critical position", "mistake", using a Key Ply heuristic as the sole Turning Point rule

**Explanation**:
Optional LLM-generated natural-language interpretation grounded in Evaluations, WDL, Candidate Lines, and structured Position facts; it does not determine Move quality. A detailed Explanation must explain why the best candidate is strong, what the actual Ply missed or omitted (or explicitly state that no engine-detected move-level omission was found when the actual Ply equals Best), the consequences of the actual Ply, and its uncertainty; optional alternatives must remain grounded in supplied candidates.
_Avoid_: "analysis" when distinguishing generated prose from engine results, ungrounded tactical claims

**LLM Profile**:
The Visitor's currently active third-party provider, region where applicable, model, reasoning preferences, and Explanation language and audience settings.
_Avoid_: "account", "server settings", "Admin configuration"

**Provider region**:
A provider-specific API deployment with its own Base URL, model catalog, credential, privacy consent, and request confirmation. Kimi exposes China and International regions.
_Avoid_: "locale", "country setting", implicit credential reuse across hosts

**Reasoning effort**:
The Visitor-requested level of third-party model reasoning for an Explanation, distinct from Stockfish search depth and subject to the selected model's capabilities.
_Avoid_: "thinking depth", "engine strength", "MultiPV"

**Reasoning dialect**:
The provider- and model-specific representation of reasoning enablement, Reasoning effort, and generation budget; OpenAI-compatible Chat Completions does not imply a shared reasoning parameter contract.
_Avoid_: "standard reasoning parameters", "universal effort field"

**Generation token field**:
The provider- or Visitor-selected request field that carries the shared generation budget, either `max_tokens` or `max_completion_tokens`.
_Avoid_: "output tokens", "budget parameter" when the exact wire field matters

**Custom Provider**:
An unknown OpenAI-compatible endpoint configured by the Visitor, whose Reasoning dialect and Generation token field are selected explicitly rather than inferred.
_Avoid_: treating "OpenAI-compatible" as proof of a Reasoning contract

**Analysis Workspace**:
The Visitor's current resumable analysis workspace, retained locally until replaced or cleared. It preserves separate Game and Position input drafts but exposes only one current Analysis result; editing a draft marks any mismatched result Stale.
_Avoid_: "account", "cloud project", "history", treating two input drafts as two simultaneous result sets

**Stale Analysis**:
A previously generated Analysis whose source input or analysis configuration no longer matches the current draft. It remains readable for reference but cannot produce new Explanations until recomputed.
_Avoid_: "current result", silently presenting stale classifications as valid

**Mixed runtime**:
An Analysis Workspace containing results produced partly by multithreaded and partly by single-threaded Stockfish after a mid-run fallback.
_Avoid_: "hybrid engine" when only the browser runtime mix is meant

## Recognition and rendering

**Recognition**:
Deriving a Placement from a Board image.
_Avoid_: "detection" (detection is one internal step), "OCR" (the model family name, not the task)

**Board image**:
A cropped, axis-aligned, two-dimensional image of a chess board — the supported input to Recognition.
_Avoid_: "photo" (perspective photos are out of scope)

**Square assignment**:
Mapping detected pieces onto the 8×8 grid by piece center to build a Placement.
_Avoid_: "per-square classification" (there is no per-square classifier; pieces are detected whole-image, then assigned)

**Square result**:
One entry of the 64-cell breakdown returned by Recognition: the piece assigned to that cell (or empty) and its detection confidence.
_Avoid_: "tile", "cell output"

**Orientation**:
The visual rotation of a Board image relative to canonical files and ranks: `normal` when the rank-1 marker sits below the board centre, `flipped` when it sits above, and `unknown` when no marker is detected.
_Avoid_: "rotation", "direction"

**Position warning**:
A machine-readable flag naming one way a FEN parses but describes an illegal Position, such as `no_white_king`. Warnings accompany a rendered image without blocking it; web labels are localized.
_Avoid_: "error" (warnings do not reject input)

**Rendering**:
Producing a Board image from a Placement or Full FEN.
_Avoid_: "drawing", "export"

## Access

**API key**:
A credential that grants access to the API, issued and revoked by the Admin.
_Avoid_: "token", "password"

**LLM API key**:
A Visitor-supplied credential for a third-party language-model provider; it is unrelated to a ChessFEN API key and is never issued by ChessFEN.
_Avoid_: bare "API key", "ChessFEN key", "Admin credential"

**Admin**:
The single operator who manages API keys through the admin page.
_Avoid_: "user", "administrator account" (there is exactly one, password-based)

**Visitor**:
An anonymous person using the public web tools and introduction pages.
_Avoid_: "user" (overloaded across Visitor, Admin, and API key holder)