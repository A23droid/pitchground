"use client";

import { useEffect, useRef, useState } from "react";
import { Check, LoaderCircle, ArrowRight } from "lucide-react";
import Link from "next/link";
import type { AnalysisStep } from "@/services/analysisService";
import { Card } from "@/components/ui/Card";
import { buttonVariants } from "@/components/ui/Button";

const titles: Record<AnalysisStep, string> = {
  saving: "Preparing your response",
  uploading: "Uploading your recording",
  submitting: "Sending your recording for analysis",
  queued: "Waiting for your results",
  reconnecting: "Reconnecting to your analysis",
  finishing: "Opening your feedback",
};

export function AnalyzingState({ stages, onDone, step, preview }: {
  stages: readonly string[];
  onDone: () => void | Promise<void>;
  step?: AnalysisStep;
  preview?: string;
}) {
  const [elapsed, setElapsed] = useState(0);
  const callback = useRef(onDone);
  useEffect(() => { callback.current = onDone; });
  useEffect(() => {
    let cancelled = false;
    // Defer through Strict Mode's initial setup/cleanup cycle. Run once per round.
    queueMicrotask(() => { if (!cancelled) void callback.current(); });
    const start = Date.now();
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => { cancelled = true; clearInterval(timer); };
  }, []);

  const saved = step === "queued" || step === "reconnecting" || step === "finishing";
  const title = step ? titles[step] : stages[0]?.replace(/\.{3}$/, "") || "Analyzing your response";
  return (
    <Card className="mx-auto w-full max-w-xl p-6 sm:p-8">
      <div className="flex items-center justify-between gap-3">
        <span className="inline-flex items-center gap-2 rounded-full bg-teal-soft px-3 py-1.5 text-xs font-medium text-teal-ink">
          {saved ? <Check size={15} /> : <LoaderCircle size={15} className="animate-spin" />}
          {saved ? "Recording saved" : "In progress"}
        </span>
        <span className="font-mono text-sm tabular-nums text-ink-soft" aria-label="Time elapsed">
          {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}
        </span>
      </div>
      <div role="status" className="mt-5">
        <h2 className="font-display text-2xl text-ink sm:text-3xl">{title}</h2>
        <p className="mt-2 text-[15px] leading-relaxed text-ink-soft">
          {saved ? "Your results will open here automatically. After a period of inactivity the speech model can take several minutes to start."
           : step ? "Keep this tab open until your recording is saved."
           : "This screen will update automatically. The first analysis after a break can take several minutes."}
        </p>
      </div>
      {preview && (
        <div className="mt-5 rounded-2xl border border-line bg-paper p-4">
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">Live transcript preview</p>
          <p className="mt-2 max-h-52 overflow-y-auto whitespace-pre-wrap break-words text-base leading-relaxed text-ink">{preview}</p>
          <p className="mt-2 text-xs text-ink-soft">Your final transcript comes from the recording.</p>
        </div>
      )}
      {saved && (
        <div className="mt-6 border-t border-line pt-5">
          <p className="mb-3 text-sm leading-relaxed text-ink-soft">
            You can leave and resume from <strong>Interview</strong> while signed in to this account. Guest sessions need the same browser.
          </p>
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} href="/dashboard">
            Continue later <ArrowRight size={15} />
          </Link>
        </div>
      )}
    </Card>
  );
}
