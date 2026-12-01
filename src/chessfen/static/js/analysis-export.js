"use strict";

import { readMessages } from "/static/js/ui-messages.js";

export function collectExportText() {
  return readMessages("export-message");
}

export function downloadText(filename, content, mediaType) {
  const blob = new Blob([content], { type: mediaType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export async function exportPgn(endpoint, payload) {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error("export_failed");
  }
  const result = await response.json();
  downloadText(
    result.filename,
    result.content,
    "application/x-chess-pgn;charset=utf-8"
  );
}

function codeFence(value, language = "") {
  const fence = value.includes("```") ? "~~~~" : "```";
  return `${fence}${language}\n${value.trimEnd()}\n${fence}`;
}

function tableCell(value) {
  return String(value ?? "").replaceAll("|", "\\|").replaceAll("\n", " ");
}

function explanationBlock(explanation, text) {
  if (!explanation) return [];
  const output = [
    `**${text.summary}:** ${explanation.summary}`,
    "",
    `**${text.best_move_rationale}:** ${explanation.best_move_rationale}`,
    "",
    `**${text.missed_opportunities}:** ${explanation.missed_opportunities}`,
    "",
    `**${text.consequences}:** ${explanation.consequences}`,
    "",
  ];
  if (explanation.alternatives) {
    output.push(
      `**${text.alternatives}:** ${explanation.alternatives}`,
      ""
    );
  }
  output.push(`**${text.uncertainty}:** ${explanation.uncertainty}`, "");
  return output;
}

function candidateBlock(lines) {
  if (!Array.isArray(lines) || !lines.length) return [];
  const output = [];
  for (const line of lines) {
    const moves = (line.moves || []).map((move) => move.san).join(" ");
    output.push(
      `${line.rank}. ${line.evaluation?.text || ""} · ${moves}`
    );
  }
  return [output.join("\n"), ""];
}

function evidenceLabel(provenance, text) {
  if (provenance.wdl_status === "native") return text.wdl_native;
  if (provenance.wdl_status === "estimated") return text.wdl_estimated;
  return text.not_available;
}

function wdlText(wdl, text) {
  if (!Array.isArray(wdl) || wdl.length !== 3) {
    return text.not_available;
  }
  const percent = (value) => `${(value * 100).toFixed(1)}%`;
  return wdl.map(percent).join(" / ");
}

function winProbabilityText(value, text) {
  return typeof value === "number"
    ? `${(value * 100).toFixed(1)}%`
    : text.not_available;
}

function assessmentDetails(assessment, text, assessmentLabels) {
  const lines = [
    `- **${text.quality}:** ${
      assessmentLabels[assessment.move_class] || "—"
    }`,
  ];
  if (assessment.tags?.length) {
    lines.push(
      `- **${text.tags}:** ` +
        assessment.tags
          .map((tag) => assessmentLabels[tag] || tag)
          .join(", ")
    );
  }
  if (assessment.loss_pct !== null && assessment.loss_pct !== undefined) {
    lines.push(
      `- **${text.win_rate_loss}:** ` +
        `${Number(assessment.loss_pct).toFixed(1)}%`
    );
  }
  if (
    assessment.turning_level &&
    assessment.turning_level !== "non_turning"
  ) {
    lines.push(
      `- **${text.turning}:** ` +
        `${assessmentLabels[assessment.turning_level] ||
          assessment.turning_level}`
    );
  }
  if (
    assessment.turning_level === "degraded" &&
    assessment.possible_decisive_turn
  ) {
    lines.push(
      `- **${text.possible_decisive}:** ${text.yes}`
    );
  }
  if (assessment.is_key) {
    lines.push(`- **${text.key_ply}:** ${text.yes}`);
  }
  if (assessment.wdl_before_S) {
    lines.push(
      `- **${text.wdl_before}:** ` +
        wdlText(assessment.wdl_before_S, text)
    );
  }
  if (assessment.wdl_after_S) {
    lines.push(
      `- **${text.wdl_after}:** ` +
        wdlText(assessment.wdl_after_S, text)
    );
  }
  lines.push(
    `- **${text.win_before}:** ` +
      winProbabilityText(assessment.win_before_S, text),
    `- **${text.win_after}:** ` +
      winProbabilityText(assessment.win_after_S, text)
  );
  lines.push(
    `- **${text.evaluation_before}:** ` +
      (assessment.best_evaluation?.text || text.not_available),
    `- **${text.evaluation_after}:** ` +
      (assessment.actual_evaluation?.text || text.not_available)
  );
  lines.push(
    `- **${text.cpl}:** ${assessment.cpl ?? "—"}`
  );
  if (assessment.mate_loss) {
    lines.push(`- **${text.mate_loss}:** ${text.yes}`);
  }
  lines.push(
    `- **${text.best_move}:** ${assessment.best_move?.san || ""}`,
    `- **${text.actual_move}:** ${assessment.actual_move?.san || ""}`,
    ""
  );
  return lines;
}

function provenanceLines(provenance, text, includeExplanations) {
  const budget =
    provenance.time_budget_ms === undefined
      ? text.not_available
      : provenance.time_budget_ms === null
        ? text.unlimited
        : `${provenance.time_budget_ms} ms`;
  const reachedMin = provenance.reached_depth_min;
  const reachedMax = provenance.reached_depth_max;
  const reached =
    reachedMin === null || reachedMin === undefined
      ? text.not_available
      : reachedMax === null ||
          reachedMax === undefined ||
          reachedMax === reachedMin
        ? String(reachedMin)
        : `${reachedMin}-${reachedMax}`;
  return [
    `- **${text.schema_version}:** ${provenance.schema_version ?? text.not_available}`,
    `- **${text.rules_version}:** ${provenance.rules_version || text.not_available}`,
    `- **${text.wdl_evidence}:** ${evidenceLabel(provenance, text)}`,
    `- **${text.engine}:** ${provenance.engine}`,
    `- **${text.depth}:** ${provenance.depth}`,
    `- **${text.multipv}:** ${provenance.multipv}`,
    `- **${text.display_lines}:** ${provenance.display_lines ?? provenance.multipv}`,
    `- **${text.time_budget}:** ${budget}`,
    `- **${text.reached_depth}:** ${reached}`,
    `- **${text.time_capped}:** ${provenance.time_capped_count ?? 0}`,
    `- **${text.resource}:** ${provenance.resource}`,
    `- **${text.provider}:** ${provenance.provider}`,
    `- **${text.model}:** ${provenance.model}`,
    `- **${text.explanations}:** ${
      includeExplanations ? text.included : text.omitted
    }`,
    "",
  ];
}

export function buildGameMarkdown({
  text,
  assessmentLabels,
  game,
  inputPgn,
  analysis,
  completed,
  explanations,
  summaryExplanation,
  includeExplanations,
  provenance,
}) {
  const sideLabel = (side) =>
    side === "white" ? provenance.white : provenance.black;
  const plyLabel = (ply) => {
    const assessment = ply.assessment;
    return (
      [
        assessmentLabels[assessment.move_class],
        ...(assessment.tags || []).map(
          (tag) => assessmentLabels[tag] || tag
        ),
      ]
        .filter(Boolean)
        .join(" · ") || "—"
    );
  };
  const qualityCounts = Object.entries(analysis.summary || {})
    .filter(([, count]) => count > 0)
    .map(([quality, count]) => `${assessmentLabels[quality] || quality}: ${count}`)
    .join(" · ");
  const lines = [
    `# ${text.game_title}`,
    "",
    `- **${provenance.white}:** ${game.white}`,
    `- **${provenance.black}:** ${game.black}`,
    `- **${text.result}:** ${game.result}`,
    "",
    `## ${text.input_pgn}`,
    "",
    codeFence(inputPgn, "pgn"),
    "",
    `## ${text.quality_summary}`,
    "",
    qualityCounts || text.not_available,
    "",
  ];
  if (includeExplanations && summaryExplanation) {
    lines.push(
      `## ${text.overall_summary}`,
      "",
      `**${text.summary}:** ${summaryExplanation.summary}`,
      "",
      `**${text.uncertainty}:** ${summaryExplanation.uncertainty}`,
      "",
    );
  }
  lines.push(
    `## ${text.mainline}`,
    "",
    `| ${text.move} | ${text.side} | ${text.san} | ${text.quality} | ` +
      `${text.evaluation_before} | ${text.evaluation_after} | ${text.cpl} |`,
    "| --- | --- | --- | --- | --- | --- | --- |",
  );
  for (const ply of analysis.plies || []) {
    lines.push(
      `| ${ply.number} | ${sideLabel(ply.side)} | ${tableCell(ply.san)} | ` +
        `${plyLabel(ply)} | ` +
        `${ply.evaluation_before?.text || ""} | ` +
        `${ply.evaluation_after?.text || ""} | ` +
        `${ply.assessment.cpl ?? "—"} |`
    );
  }
  lines.push("");
  lines.push(`## ${text.key_ply_details}`, "");
  let wroteKeyDetails = false;
  for (const ply of analysis.plies || []) {
    if (!ply.is_key) continue;
    wroteKeyDetails = true;
    lines.push(
      `### ${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san}`,
      "",
      ...assessmentDetails(ply.assessment, text, assessmentLabels)
    );
  }
  if (!wroteKeyDetails) lines.push(text.not_available, "");
  if (includeExplanations) {
    lines.push(`## ${text.key_explanations}`, "");
    let wroteExplanation = false;
    for (const ply of analysis.plies || []) {
      const stored = explanations[ply.ply];
      if (!stored) continue;
      wroteExplanation = true;
      lines.push(
        `### ${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san} — ` +
          `${plyLabel(ply)}`,
        "",
        ...explanationBlock(stored.explanation, text),
      );
    }
    if (!wroteExplanation) lines.push(text.not_available, "");
  }
  lines.push(`## ${text.candidate_lines}`, "");
  let wroteCandidates = false;
  for (const ply of analysis.plies || []) {
    const positionLines = completed[ply.ply - 1]?.lines;
    if (!Array.isArray(positionLines) || !positionLines.length) continue;
    wroteCandidates = true;
    lines.push(
      `### ${ply.number}${ply.side === "white" ? "." : "..."} ${ply.san}`,
      "",
      ...candidateBlock(positionLines)
    );
  }
  if (!wroteCandidates) lines.push(text.not_available, "");
  lines.push(
    `## ${text.provenance}`,
    "",
    ...provenanceLines(provenance, text, includeExplanations)
  );
  return lines.join("\n");
}

export function buildPositionMarkdown({
  text,
  assessmentLabels,
  inputFen,
  result,
  assessment,
  summaryExplanation,
  includeExplanations,
  provenance,
}) {
  const lines = [
    `# ${text.position_title}`,
    "",
    `## ${text.input_fen}`,
    "",
    codeFence(inputFen, "text"),
    "",
    `## ${text.evaluation}`,
    "",
    result.lines?.[0]?.evaluation?.text || text.not_available,
    "",
  ];
  if (assessment) {
    lines.push(
      `## ${text.actual_move}`,
      "",
      ...assessmentDetails(assessment, text, assessmentLabels)
    );
  }
  if (includeExplanations && result.explanation) {
    lines.push(
      `## ${text.explanation}`,
      "",
      ...explanationBlock(result.explanation, text),
    );
  }
  if (includeExplanations && summaryExplanation) {
    lines.push(
      `## ${text.position_summary}`,
      "",
      `**${text.summary}:** ${summaryExplanation.summary}`,
      "",
      `**${text.uncertainty}:** ${summaryExplanation.uncertainty}`,
      "",
    );
  }
  lines.push(
    `## ${text.candidate_lines}`,
    "",
    ...candidateBlock(result.lines || [])
  );
  lines.push(
    `## ${text.provenance}`,
    "",
    ...provenanceLines(provenance, text, includeExplanations)
  );
  return lines.join("\n");
}
