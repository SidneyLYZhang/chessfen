"use strict";

export function formatTimeBudget(
  value,
  { unlimited = "", unavailable = "" } = {}
) {
  if (value === null) {
    return unlimited;
  }
  if (value === undefined) {
    return unavailable;
  }
  return `${value} ms`;
}

export function formatDepthRange(minimum, maximum, unavailable = "") {
  if (minimum === null || minimum === undefined) {
    return unavailable;
  }
  if (
    maximum === null ||
    maximum === undefined ||
    maximum === minimum
  ) {
    return String(minimum);
  }
  return `${minimum}-${maximum}`;
}

export function searchSummary(plies = []) {
  const reachedDepths = plies
    .map((ply) => ply.assessment?.metadata?.reached_depth)
    .filter((value) => Number.isInteger(value));
  return {
    reached_depth_min: reachedDepths.length
      ? Math.min(...reachedDepths)
      : null,
    reached_depth_max: reachedDepths.length
      ? Math.max(...reachedDepths)
      : null,
    time_capped_count: plies.filter(
      (ply) => ply.assessment?.metadata?.time_capped
    ).length,
    position_count: plies.length,
  };
}

export function provenanceComplete(provenance) {
  return Boolean(
    provenance &&
      provenance.time_budget_ms !== undefined &&
      provenance.reached_depth_min !== undefined &&
      provenance.reached_depth_max !== undefined &&
      Number.isInteger(provenance.time_capped_count)
  );
}
