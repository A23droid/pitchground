"use client";

import type { ReactNode } from "react";
import { motion } from "framer-motion";
import { Card } from "@/components/ui/Card";
import { Progress } from "@/components/ui/Progress";
import { Badge } from "@/components/ui/Badge";
import type { AttemptAnalysis, CriterionFeedback } from "@/lib/types";
import { isFiller } from "@/lib/liveCaptions";

function MetricRow({ label, value, evidence, range }: {
  label: string; value: number | null; evidence?: CriterionFeedback; range?: string;
}) {
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
        <span className="text-ink-soft">{label}</span>
        <span className="shrink-0 font-mono font-semibold text-ink">
          {value === null ? "Unavailable" : `${value}%`}
        </span>
      </div>
      {value !== null && <Progress value={value} barClassName="bg-lavender-ink" />}
      {range && <p className="mt-1 text-xs text-muted">{range}</p>}
      {evidence && (
        <details className="mt-1.5 text-xs leading-relaxed text-ink-soft [overflow-wrap:anywhere]">
          <summary className="cursor-pointer font-medium text-teal-ink" aria-label={`${label} reason, proof and fix`}>Reason, proof &amp; fix</summary>
          <p className="mt-1">{evidence.reason}</p>
          <blockquote className="my-1 border-l-2 border-lavender pl-2 text-ink">“{evidence.proof}”</blockquote>
          <p><strong>Try this</strong> · {evidence.fix}</p>
        </details>
      )}
    </div>
  );
}

function Panel({ title, badge, children }: { title: string; badge?: ReactNode; children: ReactNode }) {
  return (
    <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="min-w-0">
      <Card className="h-full p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-1">
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">{title}</p>
          {badge}
        </div>
        <div className="flex flex-col gap-3 text-sm text-ink-soft">{children}</div>
      </Card>
    </motion.div>
  );
}

function VoiceRow({ label, result, target }: { label: string; result: string; target: string }) {
  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-x-1">
        <span>{label}</span>
        <span className="font-mono text-xs font-semibold text-ink">{result}</span>
      </div>
      <p className="text-xs text-muted">Target · {target}</p>
    </div>
  );
}

function Transcript({ analysis }: { analysis: AttemptAnalysis }) {
  const { voice, transcript = "", wordTimestamps: words = [] } = analysis;
  const fillers = voice.fillerEvents ?? [];
  const pauses = voice.pauseEvents ?? [];
  const markers = [
    ...pauses.filter(p => voice.longPauseSeconds != null && p.duration_sec >= voice.longPauseSeconds)
      .map(p => ({ time: p.start_sec, label: `Pause ${p.duration_sec.toFixed(1)}s`, audio: false })),
    ...fillers.filter(e => e.source === "audio" && e.start_sec != null)
      .map(e => ({ time: e.start_sec!, label: "Vocal hesitation", audio: true })),
  ].sort((a,b) => a.time - b.time);
  const annotated: ReactNode[] = [];
  let cursor = 0, marker = 0;
  // Render slices of the original transcript so spacing, punctuation and repetitions survive.
  const renderMarkers = (until: number) => {
    while (marker < markers.length && markers[marker].time <= until) {
      const event = markers[marker++];
      annotated.push(<span key={`event-${marker}`} className={`mx-1 inline-block rounded-md px-1.5 font-mono text-xs leading-6 ${event.audio ? "bg-amber-soft text-amber-ink" : "bg-lavender text-lavender-ink"}`}>{event.label}</span>);
    }
  };
  for (const word of words) {
    const raw = word.word.trim();
    if (!raw) continue;
    const start = transcript.indexOf(raw, cursor);
    if (start < 0) continue;
    annotated.push(transcript.slice(cursor, start));
    renderMarkers(word.start_sec);
    const observed = fillers.some(e => e.text && e.start_sec != null && e.end_sec != null &&
      e.start_sec < word.end_sec && e.end_sec > word.start_sec);
    const sound = isFiller(raw.replace(/[^\p{L}\p{M}]/gu, ""));
    annotated.push(observed || sound ? <mark key={start} className="rounded bg-amber-soft px-0.5 font-semibold text-amber-ink">{raw}</mark> : raw);
    cursor = start + raw.length;
  }
  annotated.push(transcript.slice(cursor));
  renderMarkers(Infinity);
  return (
    <Card className="p-5">
      <p className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Recorded transcript</p>
      <p className="whitespace-pre-wrap text-[17px] leading-8 text-ink [overflow-wrap:anywhere]">{annotated}</p>
      <p className="mt-3 text-xs leading-relaxed text-ink-soft">
        Amber marks possible fillers. A vocal hesitation indicates a sound without a reliable spelling.
        {voice.longPauseSeconds != null && ` Lavender marks gaps of ${voice.longPauseSeconds}s or longer.`}
      </p>
      {analysis.referenceAnswer && (
        <details className="mt-3 text-sm text-ink-soft">
          <summary className="cursor-pointer font-semibold text-ink">Reference answer</summary>
          <p className="mt-2">{analysis.referenceAnswer}</p>
        </details>
      )}
    </Card>
  );
}

function RoundComparison({ before, after }: { before: AttemptAnalysis; after: AttemptAnalysis }) {
  const timed = before.voice.timed && after.voice.timed;
  const rows: [string, number | null | undefined, number | null | undefined, string][] = [
    ["Correctness", before.content.correctness, after.content.correctness, "%"],
    ["Relevance", before.content.relevance, after.content.relevance, "%"],
    ["Specificity", before.content.specificity, after.content.specificity, "%"],
    ["Topic Key Points", before.content.topicUnderstanding, after.content.topicUnderstanding, "%"],
    ["Logical Structure", before.communication.structure, after.communication.structure, "%"],
    ["Clarity", before.communication.clarity, after.communication.clarity, "%"],
    ["Fluency", timed && before.voice.fillerCount != null ? before.communication.fluency : null,
      timed && after.voice.fillerCount != null ? after.communication.fluency : null, "%"],
    ["Pace", timed ? before.voice.speakingRateWpm : null, after.voice.speakingRateWpm, " WPM"],
    ["Fillers per 100 words", before.voice.fillerRatePercent, after.voice.fillerRatePercent, ""],
    ["Pauses", timed ? before.voice.pauseRatioPercent : null, after.voice.pauseRatioPercent, "%"],
    ["Eye contact", before.visual.eyeContactScore, after.visual.eyeContactScore, "%"],
    ["Posture stability", before.visual.posture, after.visual.posture, "%"],
    ["Hand gestures", before.visual.handGestureScore, after.visual.handGestureScore, "%"],
    ["Language share", before.language.englishArticulation, after.language.englishArticulation, "%"],
  ];
  return (
    <details className="rounded-2xl border border-line bg-paper-raised p-5 text-sm text-ink-soft">
      <summary className="cursor-pointer font-semibold text-teal-ink">Compare with your saved baseline</summary>
      <table className="mt-3 w-full text-right text-xs">
        <thead><tr><th className="text-left">Measure</th><th>Baseline</th><th>Pressure</th></tr></thead>
        <tbody>{rows.map(([label, a, b, unit]) => a != null && b != null && (
          <tr key={label} className="border-t border-line"><td className="py-2 text-left">{label}</td>
            <td>{a}{unit}</td><td>{b}{unit}</td></tr>
        ))}</tbody>
      </table>
    </details>
  );
}

export function AnalysisBreakdown({ analysis, headline, baseline }: {
  analysis: AttemptAnalysis; headline?: string; baseline?: AttemptAnalysis | null;
}) {
  const { voice, visual, language, communication, content, feedback } = analysis;
  const { fillerCount, fillerRatePercent, pauseCount, pauseRatioPercent, responseLatencySeconds, speakingRateWpm } = voice;
  const missingReview = analysis.reviewError?.startsWith("missing_")
    ? "The saved question has no complete answer rubric." : "The review couldn’t verify enough transcript evidence to give a score.";
  const comparable = analysis.interviewVersion && analysis.transcript;
  const timed = voice.timed && speakingRateWpm > 0;
  const measured = visual.eyeContactScore != null || visual.posture != null || visual.handGestureScore != null;
  return (
    <div className="flex flex-col gap-5">
      {headline && <h3 className="font-display text-xl text-ink">{headline}</h3>}
      {!comparable ? (
        <Card className="p-5 text-sm text-ink-soft">This recording lacks the evidence required by the current review. Record a new response to get verified scores.</Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Panel title="Answer Content">
            {analysis.contentAvailable && feedback?.correctness && feedback.relevance && feedback.specificity && feedback.coverage ? (
              <>
                <MetricRow label="Correctness" value={content.correctness} evidence={feedback.correctness} />
                <MetricRow label="Relevance" value={content.relevance} evidence={feedback.relevance} />
                <MetricRow label="Specificity" value={content.specificity} evidence={feedback.specificity} />
                <MetricRow label="Topic Key Points" value={content.topicUnderstanding} evidence={feedback.coverage} />
              </>
            ) : <p>{missingReview}</p>}
          </Panel>
          <Panel title="Delivery & Structure">
            {feedback?.structure && feedback.clarity ? (
              <>
                <MetricRow label="Logical Structure" value={communication.structure} evidence={feedback.structure} />
                <MetricRow label="Clarity" value={communication.clarity} evidence={feedback.clarity} />
              </>
            ) : <p>{missingReview}</p>}
            {timed && fillerCount != null ? <MetricRow label="Fluency" value={communication.fluency} range="Based on pace, gaps and fillers" />
              : <p>Fluency needs reliable word timing and filler detection.</p>}
          </Panel>
          <Panel title="Voice & Fillers" badge={timed && (
            <Badge variant={speakingRateWpm >= 115 && speakingRateWpm <= 155 ? "teal" : "amber"} size="sm">{speakingRateWpm} WPM</Badge>
          )}>
            <p className="text-xs text-muted">Practice target · 115–155 WPM</p>
            <VoiceRow label="Hesitations & Fillers" result={fillerCount != null && fillerRatePercent != null
              ? `${fillerCount} ${fillerCount === 1 ? "filler" : "fillers"} (${fillerRatePercent} per 100 words)` : "Audio count unavailable"} target="0–3 per 100 words" />
            {timed ? (
              <>
                <VoiceRow label="Pauses" result={pauseCount != null && pauseRatioPercent != null ? `${pauseCount} · ${pauseRatioPercent}%` : "Unavailable"} target="10–20% of speaking time" />
                <VoiceRow label="Latency" result={responseLatencySeconds != null ? `${responseLatencySeconds.toFixed(2)}s` : "Unavailable"} target="0–2s before your first word" />
              </>
            ) : <p>Word timestamps were incomplete. Pace, pauses and latency are unavailable.</p>}
          </Panel>
          <Panel title="Camera & Stress">
            {!analysis.videoRecorded ? <p>Enable camera</p> : measured ? (
              <>
                <MetricRow label="Camera Eye Contact" value={visual.eyeContactScore ?? null} />
                <MetricRow label="Posture Stability" value={visual.posture} />
                <MetricRow label="Hand Gestures & Energy" value={visual.handGestureScore ?? null} />
                <p className="text-xs text-muted">Camera estimates only. Video alone can’t establish stress.</p>
              </>
            ) : <p>{analysis.cameraPending ? "Measuring movement from your recording…" : "No reliable camera measurements. Keep your face and shoulders in frame."}</p>}
          </Panel>
          <Panel title="Language Stability">
            {language.primaryLanguage === "Unknown" ? <p>Not enough identifiable words to assess language.</p> : (
              <>
                <div className="flex justify-between gap-2">Primary language <span className="font-medium text-ink">{language.primaryLanguage}</span></div>
                <div className="flex justify-between gap-2">Code-switching <span className="font-medium text-ink">{language.switches == null ? "Unavailable" : language.switches ? `${language.switches} detected` : "Not detected"}</span></div>
                <MetricRow label={language.target ? "Target-language share" : "Dominant-language share"} value={language.englishArticulation} />
                <p className="text-xs text-muted">Estimated from spoken words and their scripts. Romanized speech can be ambiguous.</p>
              </>
            )}
          </Panel>
        </div>
      )}
      {comparable && baseline?.interviewVersion && <RoundComparison before={baseline} after={analysis} />}
      {analysis.transcript && <Transcript analysis={analysis} />}
    </div>
  );
}
