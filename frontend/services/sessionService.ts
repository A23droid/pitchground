import { authJson, RequestError } from "@/lib/api";
import type { ScenarioConfig } from "@/lib/types";

export interface BackendSession {
  id: string;
  learner_id: string;
  mode?: string;
  phase: string;
  topic: string;
  audience?: string;
  language?: string;
  difficulty?: string;
  current_action: any;
  latest_diagnosis: any;
  latest_challenge: any;
  latest_comparison: any;
  created_at?: string;
  updated_at?: string;
}

export interface BackendAttempt {
  id: string;
  session_id: string;
  role: string;
  prompt: string;
  pressure_spec: any;
}

export type InterviewRole = "baseline" | "pressure" | "retry";
export interface SavedInterview {
  session_id: string;
  topic: string;
  role: InterviewRole;
  attempt_id: string;
  analysis_status: "pending" | "queued" | "failed" | "complete";
  pressure_id: string | null;
  baseline_id: string | null;
  created_at: string;
}

export function getSavedInterviews(signal: AbortSignal) {
  return authJson<SavedInterview[]>("/v1/sessions/interview/resumable", { signal, cache: "no-store" });
}

export interface CreateSessionParams {
  mode?: "interview" | "debate" | "impromptu" | "language-diagnostic" | "recovery-training";
  topic: string;
  audience?: string;
  language?: string;
  difficulty?: string;
  policy?: Record<string, any>;
}

export async function createSession(
  config: ScenarioConfig | CreateSessionParams,
): Promise<BackendSession> {
  const mode = "mode" in config && config.mode ? config.mode : "interview";
  return authJson<BackendSession>("/v1/sessions", {
    method: "POST",
    body: JSON.stringify({
      mode,
      topic: config.topic,
      audience: config.audience || "",
      language: config.language || "English",
      difficulty: config.difficulty || "Standard",
      policy: "policy" in config ? config.policy : undefined,
    }),
  });
}

export async function completeSession(
  sessionId: string,
  data?: {
    phase?: string;
    diagnosis?: any;
    transcript?: string;
    metrics?: any;
  },
): Promise<BackendSession> {
  return authJson<BackendSession>(`/v1/sessions/${sessionId}/complete`, {
    method: "POST",
    body: JSON.stringify(data || { phase: "completed" }),
  });
}

export async function getSession(sessionId: string): Promise<BackendSession> {
  return authJson<BackendSession>(`/v1/sessions/${sessionId}`, { cache: "no-store", signal: AbortSignal.timeout(60000) });
}

export async function advanceSession(sessionId: string, fromPhase: string, baselineAttemptId?: string): Promise<BackendSession> {
  return authJson<BackendSession>(`/v1/sessions/${sessionId}/advance`, {
    method: "POST",
    body: JSON.stringify({ from_phase: fromPhase, baseline_attempt_id: baselineAttemptId }),
    signal: AbortSignal.timeout(120000),
  });
}

export async function createAttempt(
  sessionId: string,
  role: "baseline" | "pressure" | "retry" | string,
  options?: { language?: string; prompt?: string; interruption_sec?: number },
): Promise<BackendAttempt> {
  return authJson<BackendAttempt>(`/v1/sessions/${sessionId}/attempts`, {
    method: "POST",
    signal: AbortSignal.timeout(60000),
    body: JSON.stringify({ role, ...options }),
  });
}

export async function uploadAttemptMedia(
  sessionId: string,
  attemptId: string,
  audioBlob: Blob,
  videoBlob?: Blob | null,
): Promise<void> {
  const body = new FormData();
  const audioExt = audioBlob.type.includes("mp4") ? "m4a" : audioBlob.type.includes("ogg") ? "ogg" : "webm";
  body.append("audio", audioBlob, `audio.${audioExt}`);
  if (videoBlob && videoBlob.size > 0) {
    body.append("video", videoBlob, videoBlob.type.includes("mp4") ? "video.mp4" : "video.webm");
  }
  await authJson(`/v1/sessions/${sessionId}/attempts/${attemptId}/media`, {
    method: "POST",
    body,
    signal: AbortSignal.timeout(180000),
  });
}

export async function completeAttempt(sessionId: string, attemptId: string): Promise<void> {
  await authJson(`/v1/sessions/${sessionId}/attempts/${attemptId}/complete`, { method: "POST", signal: AbortSignal.timeout(150000) });
}

export async function getAttempt(sessionId: string, attemptId: string, signal?: AbortSignal): Promise<any> {
  const timeout = AbortSignal.timeout(110000);
  return authJson(`/v1/sessions/${sessionId}/attempts/${attemptId}`, {
    cache: "no-store", signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
}

export async function waitForPhase(
  sessionId: string,
  phases: string[],
  timeoutMs = 90000,
): Promise<BackendSession> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const session = await getSession(sessionId);
    if (phases.includes(session.phase)) return session;
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error(`Timed out waiting for phases: ${phases.join(", ")}`);
}

export async function waitForAttemptComplete(
  sessionId: string,
  attemptId: string,
  timeoutMs = 1800000,
  options?: { signal: AbortSignal; onPoll: (state: "queued" | "reconnecting") => void },
): Promise<any> {
  const start = Date.now();
  let failures = 0;
  while (Date.now() - start < timeoutMs) {
    options?.signal.throwIfAborted();
    try {
      const attempt = await getAttempt(sessionId, attemptId, options?.signal);
      if (attempt.analysis_status === "complete") {
        if (!attempt.metrics) throw new Error("The analysis returned no measurements. Check again.");
        return attempt;
      }
      if (attempt.analysis_status === "failed") {
        const error = attempt.analysis_error;
        throw new Error((error?.message || "Analysis failed.") + (error?.retry_after ? ` Retry in ${error.retry_after}s.` : ""));
      }
      if (attempt.analysis_status !== "queued") throw new Error("Analysis did not start. Retry your saved response.");
      failures = 0;
      options?.onPoll("queued");
    } catch (error) {
      const temporary = error instanceof RequestError
        ? [0, 408, 429].includes(error.status) || error.status >= 500
        : error instanceof Error && error.name === "TimeoutError";
      if (!temporary || ++failures > 4) throw error;
      options?.onPoll("reconnecting");
    }
    const delay = failures ? Math.min(15000, 2000 * 2 ** failures) : Date.now() - start < 30000 ? 2200 : 5000;
    await new Promise((resolve) => setTimeout(resolve, delay));
  }
  throw new Error("Analysis is taking longer than expected. Check the saved recording again.");
}

export async function waitForAttemptTranscript(sessionId: string, attemptId: string, timeoutMs = 1800000): Promise<any> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const attempt = await getAttempt(sessionId, attemptId);
    if (attempt.transcript_validated && attempt.transcript?.text?.trim()) return attempt;
    if (attempt.analysis_status === "failed") throw new Error(attempt.analysis_error?.message || "Transcription failed. Retry this recording.");
    await new Promise(r => setTimeout(r, 2000));
  }
  throw new Error("Transcription is taking too long. Retry this recording.");
}

export async function getDiagnosis(sessionId: string): Promise<any> {
  return authJson(`/v1/sessions/${sessionId}/diagnosis`);
}

export async function getChallenge(sessionId: string): Promise<any> {
  return authJson(`/v1/sessions/${sessionId}/challenge`);
}

export async function getComparison(sessionId: string): Promise<any> {
  return authJson(`/v1/sessions/${sessionId}/comparison`);
}

export function questionFromAction(action: any, round: "baseline" | "pressure" | "replay" | "retry") {
  const prompt = action?.question_spec?.prompt_text;
  if (typeof prompt !== "string" || !prompt.trim()) throw new Error("The question is not ready. Please retry.");
  const timeLimit = action?.pressure_spec?.time_limit_sec;
  return {
    id: `q-${round}-${Date.now()}`,
    prompt,
    round,
    pressure: timeLimit ? ("time-limit" as const) : ("none" as const),
    timeLimitSeconds: timeLimit || undefined,
  };
}
