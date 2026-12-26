"use client";

import { motion } from "framer-motion";
import { Card } from "@/components/ui/Card";
import { Progress } from "@/components/ui/Progress";
import { Badge } from "@/components/ui/Badge";
import type { AttemptAnalysis } from "@/lib/types";

function MetricRow({ label, value, suffix = "%" }: { label: string; value: number | null; suffix?: string }) {
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between text-xs">
        <span className="text-ink-soft">{label}</span>
        <span className="font-mono font-semibold text-ink">
          {value === null ? "Not measured" : `${value}${suffix}`}
        </span>
      </div>
      <Progress value={value === null ? 0 : suffix === "%" ? value : Math.min(100, value)} barClassName="bg-lavender-ink" />
    </div>
  );
}

export function AnalysisBreakdown({ analysis, headline }: { analysis: AttemptAnalysis; headline?: string }) {
  const { voice } = analysis;
  const words = analysis.wordTimestamps ?? [];
  const events = voice.fillerEvents ?? [];
  const pauses = voice.pauseEvents ?? words.flatMap((word, i) => {
    const prev = words[i - 1];
    if (!prev || word.start_sec - prev.end_sec < 0.5) return [];
    if (events.some(e => e.start_sec != null && e.end_sec != null && e.start_sec < word.start_sec && e.end_sec > prev.end_sec)) return [];
    return [{start_sec: prev.end_sec, end_sec: word.start_sec, duration_sec: word.start_sec - prev.end_sec, source: "word_gap" as const}];
  });
  const stress = analysis.visual.stressScore;
  const stressVariant = (stress ?? 0) <= 30 ? "teal" : (stress ?? 0) <= 60 ? "amber" : "rose";

  return (
    <div className="flex flex-col gap-5">
      {headline && (
        <div className="flex items-center justify-between">
          <h3 className="font-display text-xl text-ink">{headline}</h3>
          <Badge variant={analysis.overallScore >= 75 ? "teal" : analysis.overallScore >= 55 ? "amber" : "rose"} size="md">
            Overall {analysis.overallScore}
          </Badge>
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {/* 1. Content Card */}
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}>
          <Card className="p-5 h-full flex flex-col justify-between">
            <div>
              <p className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Answer Content</p>
              <div className="flex flex-col gap-3">
                <MetricRow label="Correctness" value={analysis.contentAvailable === false ? null : analysis.content.correctness} />
                <MetricRow label="Relevance & Specificity" value={analysis.contentAvailable === false ? null : analysis.content.relevance} />
                <MetricRow label="Topic Key Points" value={analysis.contentAvailable === false ? null : analysis.content.topicUnderstanding} />
              </div>
            </div>
          </Card>
        </motion.div>

        {/* 2. Communication Card */}
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.05 }}>
          <Card className="p-5 h-full flex flex-col justify-between">
            <div>
              <p className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Delivery & Structure</p>
              <div className="flex flex-col gap-3">
                <MetricRow label="Logical Structure" value={analysis.structureAvailable === false ? null : analysis.communication.structure} />
                <MetricRow label="Clarity" value={analysis.communication.clarity} />
                <MetricRow label="Fluency" value={analysis.communication.fluency} />
              </div>
            </div>
          </Card>
        </motion.div>

        {/* 3. Voice & Fillers Card */}
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.1 }}>
          <Card className="p-5 h-full flex flex-col justify-between">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <p className="text-xs font-semibold uppercase tracking-wide text-muted">Voice & Fillers</p>
                <Badge title="Recognized words per minute of the full recording, including pauses" variant={analysis.voice.speakingRateWpm >= 115 && analysis.voice.speakingRateWpm <= 155 ? "teal" : "amber"} size="sm">
                  {analysis.voice.speakingRateWpm} WPM
                </Badge>
              </div>
              <div className="flex flex-col gap-2.5 text-sm">
                <div className="flex justify-between items-center">
                  <span className="text-ink-soft">Hesitations & Fillers</span>
                  <span className="font-mono font-semibold text-ink">
                    {voice.fillerCount ?? (voice.lexicalFillerCount ? `${voice.lexicalFillerCount} in text` : "Not measured")} {analysis.voice.fillerRatePercent != null ? `(${analysis.voice.fillerRatePercent}/100)` : ""}
                  </span>
                </div>
                <div className="flex justify-between items-center">
                  <span className="text-ink-soft">Pauses</span>
                  <span className="font-mono font-semibold text-ink">
                    {voice.pauseCount ?? "Not measured"}{voice.pauseRatioPercent != null && ` · ${voice.pauseRatioPercent}% quiet`}
                  </span>
                </div>
                <div className="flex justify-between items-center">
                  <span className="text-ink-soft">Latency</span>
                  <span className="font-mono font-semibold text-ink">{analysis.voice.responseLatencySeconds === null ? "Not measured" : `${analysis.voice.responseLatencySeconds.toFixed(2)}s`}</span>
                </div>
              </div>
            </div>
          </Card>
        </motion.div>

        {/* 4. Computer Vision & Stress Card */}
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.15 }}>
          <Card className="p-5 h-full flex flex-col justify-between">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <p className="text-xs font-semibold uppercase tracking-wide text-muted">Camera & Stress</p>
                <Badge variant={stressVariant} size="sm">
                  {stress == null ? "Not measured" : `Tension estimate (${stress}%)`}
                </Badge>
              </div>
              <div className="flex flex-col gap-3">
                <MetricRow label="Camera Eye Contact" value={analysis.visualAvailable === false ? null : analysis.visual.eyeContactScore ?? analysis.visual.gaze} />
                <MetricRow label="Posture Stability" value={analysis.visualAvailable === false ? null : analysis.visual.posture} />
                <MetricRow label="Hand Gestures & Energy" value={analysis.visual.handGestureScore ?? null} />
              </div>
            </div>
          </Card>
        </motion.div>

        {/* 5. Language Card */}
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.2 }}>
          <Card className="p-5 h-full flex flex-col justify-between">
            <div>
              <p className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Language Stability</p>
              <div className="flex flex-col gap-2.5 text-sm">
                <div className="flex justify-between">
                  <span className="text-ink-soft">Primary language</span>
                  <span className="font-medium text-ink">{analysis.language.primaryLanguage}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-ink-soft">Code-switching</span>
                  <span className="font-medium text-ink">{analysis.language.codeSwitchingDetected === null ? "Not measured" : analysis.language.codeSwitchingDetected ? "Detected" : "Not detected"}</span>
                </div>
                <MetricRow label="Target-language share" value={analysis.language.englishArticulation} />
              </div>
            </div>
          </Card>
        </motion.div>
      </div>

      {analysis.transcript && (
        <Card className="p-5">
          <p className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Recorded transcript</p>
          <p className="text-[17px] leading-8 text-ink [overflow-wrap:anywhere]">
            {words.length ? words.map((word, index) => {
              const filler = events.some(e => e.text && e.start_sec != null && e.end_sec != null &&
                e.start_sec < word.end_sec && e.end_sec > word.start_sec);
              const gaps = pauses.filter(p => p.end_sec <= word.start_sec && p.end_sec > (words[index - 1]?.start_sec ?? 0));
              return (
                <span key={index}>
                  {gaps.map(p => (
                    <span key={p.start_sec} className="mx-1 inline-block rounded-md bg-lavender px-1.5 font-mono text-xs leading-6 text-lavender-ink">
                      {p.source === "vad" ? "pause" : "gap"} {p.duration_sec.toFixed(1)}s
                    </span>
                  ))}
                  {filler ? <mark className="rounded bg-amber-soft px-0.5 font-semibold text-amber-ink">{word.word}</mark> : word.word}{" "}
                </span>
              );
            }) : analysis.transcript}
          </p>
          {events.length > 0 && (
            <div className="mt-4 flex flex-wrap gap-2">
              {events.map((event, index) => (
                <span key={index} className="rounded-lg bg-amber-soft px-2.5 py-1 text-sm text-amber-ink">
                  {event.text || "Vocal hesitation"}
                  {event.start_sec != null && ` · ${event.start_sec.toFixed(1)}s`}
                </span>
              ))}
            </div>
          )}
          <p className="mt-3 text-xs leading-relaxed text-ink-soft">
            {voice.fillerDetectionStatus === "complete" ? "Highlighted words and vocal hesitations are estimates from the transcript and audio." : "Only transcript matches are available for this recording."}
            {pauses.some(p => p.source === "word_gap") && " Gaps of at least half a second between words may contain sounds. The pause count uses the audio."}
          </p>
        </Card>
      )}
      {analysis.answerFeedback && <Card className="p-5"><p className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">Answer review</p><p className="text-sm text-ink-soft">{analysis.answerFeedback}</p>{analysis.referenceAnswer && <details className="mt-3 text-sm text-ink-soft"><summary className="cursor-pointer font-semibold text-ink">Example answer</summary><p className="mt-2">{analysis.referenceAnswer}</p></details>}</Card>}
      {/* 6. Actionable Improvements & Coaching Tips */}
      {analysis.improvements && analysis.improvements.length > 0 && (
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.25 }}>
          <Card className="p-5 border-l-4 border-l-lavender-ink bg-lavender-paper/30">
            <div className="mb-3 flex items-center gap-2">
              <span className="inline-block w-2 h-2 rounded-full bg-lavender-ink animate-pulse" />
              <p className="text-xs font-bold uppercase tracking-wider text-ink">Actionable Improvement Coaching</p>
            </div>
            <ul className="space-y-2 text-sm text-ink-soft">
              {analysis.improvements.map((tip, idx) => (
                <li key={idx} className="flex items-start gap-2.5">
                  <span className="font-mono text-xs font-bold text-lavender-ink mt-0.5">•</span>
                  <span>{tip}</span>
                </li>
              ))}
            </ul>
          </Card>
        </motion.div>
      )}
    </div>
  );
}
