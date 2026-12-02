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

export function completedSearchSummary(completed = []) {
  const searched = completed.filter(
    (entry) => entry && Number.isInteger(entry.reachedDepth)
  );
  const reachedDepths = searched.map((entry) => entry.reachedDepth);
  return {
    reached_depth_min: reachedDepths.length
      ? Math.min(...reachedDepths)
      : null,
    reached_depth_max: reachedDepths.length
      ? Math.max(...reachedDepths)
      : null,
    time_capped_count: searched.filter(
      (entry) => entry.timeCapped
    ).length,
    position_count: searched.length,
  };
}

export function searchProvenanceParts({
  engine,
  resource,
  runtime,
  depth,
  engineMultipv,
  timeBudget,
  labels,
}) {
  return [
    engine,
    resource,
    runtime,
    `${labels.depth} ${depth}`,
    `MultiPV ${engineMultipv}`,
    `${labels.time_budget} ${formatTimeBudget(timeBudget, {
      unlimited: labels.unlimited,
      unavailable: labels.not_available,
    })}`,
  ];
}
