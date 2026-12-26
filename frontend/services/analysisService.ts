import type { AttemptAnalysis, DiagnosisMetricDelta, FailureDiagnosis } from "@/lib/types";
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
      return signalBundleToAttemptAnalysis(saved.metrics, attemptId);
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
  return signalBundleToAttemptAnalysis(attempt.metrics, attemptId);
}

export async function fetchSessionDiagnosis(sessionId: string): Promise<FailureDiagnosis> {
  const d = await getDiagnosis(sessionId);
  return mapDiagnosis(d);
}

export async function fetchSessionComparison(sessionId: string): Promise<DiagnosisMetricDelta[]> {
  const c = await getComparison(sessionId);
  return comparisonToDeltas(c);
}
