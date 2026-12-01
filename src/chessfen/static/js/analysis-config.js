"use strict";

export const ANALYSIS_DEPTH = 16;
export const DEFAULT_TIME_BUDGET_MS = 2000;
export const TIME_BUDGET_OPTIONS = [500, 1000, 2000, 4000];

export function normalizeTimeBudget(value) {
  const number = Number(value);
  if (number === 0 || value === null) {
    return null;
  }
  if (TIME_BUDGET_OPTIONS.includes(number)) {
    return number;
  }
  return DEFAULT_TIME_BUDGET_MS;
}
