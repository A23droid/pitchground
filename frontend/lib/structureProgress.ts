import type { ProgressPoint } from "@/lib/types";

export function structureProgress(data: ProgressPoint[]) {
  const points = data.filter((p): p is ProgressPoint & { structure: number } =>
    p.structure !== null && Number.isFinite(p.structure) && p.structure >= 0 && p.structure <= 100);
  const latest = points.at(-1);
  const previous = points.at(-2);
  if (!latest) {
    return { points, description: data.length
      ? "No structure score is available for your completed sessions yet."
      : "Complete a recorded session to see your structure scores here." };
  }
  const score = `Your latest structure score was ${latest.structure}/100.`;
  if (!previous) return { points, description: score };
  const change = latest.structure - previous.structure;
  const comparison = change === 0
    ? "It matched your previous score."
    : `That’s ${Math.abs(change)} ${Math.abs(change) === 1 ? "point" : "points"} ${change > 0 ? "higher" : "lower"} than your previous score.`;
  return { points, description: `${score} ${comparison}` };
}
