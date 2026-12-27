import type { AttemptAnalysis, DiagnosisMetricDelta, FailureDiagnosis } from "@/lib/types";
import { authFetch, authJson } from "@/lib/api";
import {
  completeAttempt,
  getAttempt,
  uploadAttemptMedia,
  waitForAttemptComplete,
} from "@/services/sessionService";
import { signalBundleToAttemptAnalysis, mapDiagnosis, comparisonToDeltas } from "@/lib/signalMapper";
import { getComparison, getDiagnosis } from "@/services/sessionService";

export const ANALYSIS_STAGES = ["Analyzing your response"] as const;

export const DIAGNOSIS_STAGES = ["Preparing your challenge"] as const;

export type AnalysisStep = "saving" | "uploading" | "submitting" | "queued" | "reconnecting" | "finishing";

// On-device measurements never replace valid server values or get submitted as trusted scores.
export async function measureCamera(sessionId: string, result: AttemptAnalysis, video: Blob | null,
                                    signal: AbortSignal): Promise<AttemptAnalysis> {
  const visual = { ...result.visual };
  try {
    const { analyzeCamera } = await import("@/lib/recordedVision");
    if (!video) {
      const response = await authFetch(`/v1/sessions/${sessionId}/attempts/${result.attemptId}/camera`, {
        signal: AbortSignal.any([signal, AbortSignal.timeout(70000)]), cache: "no-store",
      });
      if (!response.ok) throw new Error("Video unavailable");
      video = await response.blob();
    }
    const camera = await analyzeCamera(video, signal);
    if (camera && camera.frames > 0) {
      if (camera.gaze_away != null) {
        visual.eyeContactScore ??= Math.round((1 - camera.gaze_away) * 100);
        visual.gaze ??= visual.eyeContactScore;
      }
      if (camera.posture_stability != null) visual.posture ??= Math.round(camera.posture_stability * 100);
      if (camera.gesture_energy != null) {
        visual.handGestureScore ??= Math.round(camera.gesture_energy * 100);
        visual.engagement ??= visual.handGestureScore;
      }
    }
  } catch {
    // A failed camera pass must never discard a completed speech result.
  }
  return { ...result, visual, cameraPending: false,
    visualAvailable: [visual.gaze, visual.posture, visual.handGestureScore].some(n => n != null) };
}

function mapRecordedResult(saved: { metrics: unknown; video_recorded?: boolean }, id: string) {
  const result = signalBundleToAttemptAnalysis(saved.metrics, id);
  result.videoRecorded ||= !!saved.video_recorded;
  result.cameraPending = result.videoRecorded && [result.visual.gaze, result.visual.posture,
    result.visual.handGestureScore].some(n => n == null);
  return result;
}

export async function retryAnswerReview(sessionId: string, attemptId: string): Promise<AttemptAnalysis> {
  const metrics = await authJson<unknown>(`/v1/sessions/${sessionId}/attempts/${attemptId}/review`, {
    method: "POST", signal: AbortSignal.timeout(110000),
  });
  return signalBundleToAttemptAnalysis(metrics, attemptId);
}

export async function analyzeInterviewAttempt(opts: {
  sessionId: string;
  attemptId: string;
  audioBlob?: Blob;
  videoBlob?: Blob | null;
  alreadyUploaded: boolean;
  onUploaded: () => void;
  onStep: (step: AnalysisStep) => void;
  signal: AbortSignal;
}): Promise<AttemptAnalysis> {
  const { sessionId, attemptId, onStep, signal } = opts;
  let submit = true;
  if (!opts.alreadyUploaded) {
    if (!opts.audioBlob) throw new Error("Choose a recording before submitting.");
    onStep("uploading");
    await uploadAttemptMedia(sessionId, attemptId, opts.audioBlob, opts.videoBlob);
    opts.onUploaded();
  } else {
    // An interrupted POST may already have queued the recording. Check before retrying.
    const saved = await getAttempt(sessionId, attemptId, signal);
    if (saved.analysis_status === "complete" && saved.metrics) {
      onStep("finishing");
      return mapRecordedResult(saved, attemptId);
    }
    submit = saved.analysis_status === "pending" || saved.analysis_status === "failed";
  }
  signal.throwIfAborted();
  if (submit) {
    onStep("submitting");
    await completeAttempt(sessionId, attemptId);
  }
  onStep("queued");
  const attempt = await waitForAttemptComplete(sessionId, attemptId, undefined, { signal, onPoll: onStep });
  signal.throwIfAborted();
  onStep("finishing");
  return mapRecordedResult(attempt, attemptId);
}

export async function fetchSessionDiagnosis(sessionId: string): Promise<FailureDiagnosis> {
  const d = await getDiagnosis(sessionId);
  return mapDiagnosis(d);
}

export async function fetchSessionComparison(sessionId: string): Promise<DiagnosisMetricDelta[]> {
  const c = await getComparison(sessionId);
  return comparisonToDeltas(c);
}
