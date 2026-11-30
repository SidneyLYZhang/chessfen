"use strict";

function appendGroup(target, titleText, rows) {
  if (!target) {
    return;
  }
  const section = document.createElement("section");
  section.className = "analysis-fact-group";
  const title = document.createElement("h4");
  title.textContent = titleText;
  const list = document.createElement("dl");
  list.className = "analysis-fact-list";
  for (const [label, value] of rows) {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const detail = document.createElement("dd");
    detail.textContent = value;
    item.append(term, detail);
    list.append(item);
  }
  section.append(title, list);
  target.append(section);
}

function yesNo(value, text) {
  return value ? text.yes : text.no;
}

function pieceText(value, text) {
  return value ? text[value] || value : text.none;
}

function attackedText(items, text) {
  if (!Array.isArray(items) || !items.length) {
    return text.none;
  }
  return items
    .map((item) => {
      const color =
        item.color === "white" ? text.white : text.black;
      return `${item.square} · ${pieceText(item.piece, text)} · ${color} ×${item.attackers}`;
    })
    .join("\n");
}

function materialText(change, text) {
  if (!change) {
    return text.none;
  }
  return (
    `${text.white} ${change.white_points >= 0 ? "+" : ""}${change.white_points}` +
    ` · ${text.black} ${change.black_points >= 0 ? "+" : ""}${change.black_points}` +
    ` · ${text.pieces} ${text.white} ${change.white_pieces >= 0 ? "+" : ""}${change.white_pieces}` +
    ` / ${text.black} ${change.black_pieces >= 0 ? "+" : ""}${change.black_pieces}`
  );
}

export function renderFactGroups(
  exactTarget,
  indicatorTarget,
  exactFacts,
  indicators,
  text
) {
  if (exactTarget) {
    exactTarget.replaceChildren();
  }
  if (indicatorTarget) {
    indicatorTarget.replaceChildren();
  }
  if (!exactFacts) {
    return;
  }
  const exactRows = [
    [text.before_fen, exactFacts.before_fen || text.none],
    [text.after_fen, exactFacts.after_fen || text.none],
    [text.piece, pieceText(exactFacts.piece, text)],
    [
      text.captured_piece,
      pieceText(exactFacts.captured_piece, text),
    ],
    [
      text.captured_color,
      exactFacts.captured_color
        ? text[exactFacts.captured_color] || exactFacts.captured_color
        : text.none,
    ],
    [text.promotion, pieceText(exactFacts.promotion, text)],
    [text.capture, yesNo(exactFacts.is_capture, text)],
    [text.check, yesNo(exactFacts.is_check, text)],
    [text.checkmate, yesNo(exactFacts.is_checkmate, text)],
    [text.castling, yesNo(exactFacts.is_castling, text)],
    [
      text.material_change,
      materialText(exactFacts.material_change, text),
    ],
    [text.legal_move_count, String(exactFacts.legal_move_count ?? "—")],
    [
      text.castling_rights_before,
      exactFacts.castling_rights_before || text.none,
    ],
    [
      text.castling_rights_after,
      exactFacts.castling_rights || text.none,
    ],
    [text.attacked_before, attackedText(exactFacts.attacked_before, text)],
    [text.attacked_after, attackedText(exactFacts.attacked_after, text)],
  ];
  appendGroup(exactTarget, text.exact_facts, exactRows);

  if (!indicators) {
    return;
  }
  const change = indicators.pawn_structure_change || {};
  const indicatorRows = [
    [text.doubled_pawns, String(indicators.doubled_pawns ?? "—")],
    [text.isolated_pawns, String(indicators.isolated_pawns ?? "—")],
    [text.passed_pawns, String(indicators.passed_pawns ?? "—")],
    [text.open_files, String(indicators.open_files ?? "—")],
    [
      text.king_zone_attackers,
      String(indicators.king_zone_attackers ?? "—"),
    ],
    [
      text.pawn_structure_change,
      `${text.doubled_pawns} ${change.doubled_pawns ?? 0} · ` +
        `${text.isolated_pawns} ${change.isolated_pawns ?? 0} · ` +
        `${text.passed_pawns} ${change.passed_pawns ?? 0} · ` +
        `${text.open_files} ${change.open_files ?? 0}`,
    ],
  ];
  appendGroup(indicatorTarget, text.heuristic_indicators, indicatorRows);
}
