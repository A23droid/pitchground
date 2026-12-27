import { getAuth } from "@/lib/auth";
import { authJson } from "@/lib/api";
import type { LearnerProfile, RecentSessionSummary, TrainingMode } from "@/lib/types";

type BackendProfile = {
  language_comparison: LearnerProfile["languageComparison"];
  language_scores: { language: string; score: number; basis?: string; sessions?: number }[];
  recommendation?: { weakness: string; mode: TrainingMode; reason: string } | null;
  scored_sessions?: number;
  pressure_drops: number[];
  display_name: string; sessions_completed: number; streak_days: number;
  dimensions: { id: string; score: number; n: number; trend: LearnerProfile["weaknesses"][number]["trend"] }[];
  progress: LearnerProfile["progress"];
  recent_sessions: { id: string; topic: string; mode: TrainingMode; phase: string; created_at: string;
    overall_score: number | null; score_delta: number | null; metrics_verified: boolean; primary_weakness: string | null }[];
};

const pendingProfiles=new Map<string,Promise<BackendProfile>>();
function loadProfile(): Promise<BackendProfile> {
  const id=getAuth()?.learnerId;
  if (!id) return Promise.reject(new Error("Your session is incomplete. Sign in again."));
  const pending=pendingProfiles.get(id);
  if (pending) return pending;
  const request=authJson<BackendProfile>(`/v1/learners/${id}/profile`).finally(()=>pendingProfiles.delete(id));
  pendingProfiles.set(id,request);
  return request;
}
const title = (id: string) => id.replace(/_/g, " ").replace(/\b\w/g, (v) => v.toUpperCase());

function nextPractice(p: BackendProfile): LearnerProfile["recommendedNext"] {
  const next = p.recommendation;
  if ((p.scored_sessions ?? 0) >= 2 && next?.weakness.trim() && next.reason.trim()) {
    const weakness = title(next.weakness);
    return { title: `Practice ${weakness}`, weakness, reason: next.reason, href: `/${next.mode}` };
  }
  if (!p.sessions_completed) return {
    title: "Start training", weakness: "", href: "/start",
    reason: "Complete a recorded session to start building your practice history.",
  };
  return {
    title: "Continue training", weakness: "", href: "/start",
    reason: (p.scored_sessions ?? 0) < 2
      ? "Complete two fully analyzed sessions to check for recurring difficulties."
      : "No recurring difficulty stands out. Try a new topic to test your skills.",
  };
}

const languages: Record<string, string> = { en: "English", hi: "Hindi", ml: "Malayalam", mixed: "Mixed" };

export async function getLearnerProfile(): Promise<LearnerProfile> {
  const p = await loadProfile();
  const measured = p.dimensions.filter((d) => d.n > 0 && Number.isFinite(d.score));
  return {
    name: p.display_name, sessionsCompleted: p.sessions_completed, streakDays: p.streak_days,
    strengths: measured.filter((d) => d.score >= 75).map((d) => ({ id: d.id, label: title(d.id),
      description: `${Math.round(d.score)}/100 across ${d.n} analyzed responses.` })),
    weaknesses: measured.filter((d) => d.score < 75).map((d) => ({ id: d.id, label: title(d.id),
      severity: d.score < 50 ? "high" : "medium", trend: d.trend,
      description: `${Math.round(d.score)}/100 across ${d.n} analyzed responses. Trend is calculated only when comparable recorded history is sufficient.` })),
    pressurePatterns: p.pressure_drops.length ? [{ type: "Time pressure", impact: p.pressure_drops.reduce((a,b)=>a+b,0)/p.pressure_drops.length>20 ? "High impact" : "Low impact", note: `Average measured fluency change: ${Math.round(-p.pressure_drops.reduce((a,b)=>a+b,0)/p.pressure_drops.length)} points across ${p.pressure_drops.length} paired sessions.` }] : [],
    languagePatterns: p.language_scores
      .filter(s => s.basis === "fluency_structure" && (s.sessions ?? 0) > 0 && Number.isFinite(s.score))
      .map(s => {
        const score = Math.round(s.score);
        return { language: languages[s.language] ?? s.language, score,
          level: score >= 75 ? "Strong" : score >= 50 ? "Developing" : "Needs work" };
      }),
    languageComparison: p.language_comparison, progress: p.progress,
    recommendedNext: nextPractice(p),
  };
}
export async function getRecentSessions(): Promise<RecentSessionSummary[]> {
  const p = await loadProfile();
  return p.recent_sessions.map(s => {
    const completed = s.phase === "completed" && s.metrics_verified;
    const scored = completed && (p.scored_sessions ?? 0) > 0 && s.overall_score !== null
      && Number.isFinite(s.overall_score) && s.overall_score >= 0 && s.overall_score <= 100;
    return { id: s.id, topic: s.topic, mode: s.mode, date: new Date(s.created_at).toLocaleDateString(),
      overallScore: scored ? s.overall_score : null, scoreDelta: scored ? s.score_delta : null,
      primaryWeakness: s.phase !== "completed" ? "In progress"
        : !scored ? "Analysis incomplete" : s.primary_weakness || "No diagnosis yet",
      status: completed ? "completed" : "in-progress" };
  });
}
export async function saveGenericSession(session: { sessionId: string }) {
  if (!session.sessionId) throw new Error("A recorded session is required.");
  await authJson(`/v1/sessions/${session.sessionId}/complete`, { method: "POST", body: JSON.stringify({}) });
}
