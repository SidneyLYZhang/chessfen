"use strict";

export function lineWdlStatus(lines) {
  if (!Array.isArray(lines) || !lines.length) {
    return "estimated";
  }
  const native = lines.filter((line) => line.wdl).length;
  if (native === 0) {
    return "estimated";
  }
  return native === lines.length ? "native" : "estimated";
}

export function lineSetsWdlStatus(lineSets) {
  const statuses = (lineSets || [])
    .filter((lines) => Array.isArray(lines) && lines.length)
    .map(lineWdlStatus);
  if (statuses.length && statuses.every((status) => status === "native")) {
    return "native";
  }
  return "estimated";
}

export function withoutWdl(lines) {
  return lines.map((line) => ({ ...line, wdl: null }));
}
