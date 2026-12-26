"use client";

import { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { Mic, ArrowRight, Zap } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Badge } from "@/components/ui/Badge";
import { LiveCaptions, useLiveCaptions } from "@/components/shared/LiveCaptions";
import { openResponseStream, recordResponse, type ResponseMedia, type ResponseRecorder } from "@/lib/recordResponse";

export function InterruptionRecordingPanel({
  prompt,
  onSubmit,
}: {
  prompt: string;
  onSubmit: (payload: import("@/components/interview/RecordingPanel").RecordingSubmitPayload, interruptionSec: number) => void;
}) {
  const [phase, setPhase] = useState<"ready" | "typing-before" | "interrupted" | "typing-after" | "done">("ready");
  const [error, setError] = useState<string | null>(null);
  const [media, setMedia] = useState<ResponseMedia | null>(null);
  const [requesting, setRequesting] = useState(false);
  const captions = useLiveCaptions("English");
  const [interruptionSec, setInterruptionSec] = useState<number | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const recorder = useRef<ResponseRecorder | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const permissionRequest = useRef(0);
  useEffect(() => () => {
    permissionRequest.current++;
    if (timer.current) clearTimeout(timer.current);
    recorder.current?.dispose();
    stream.current?.getTracks().forEach((track) => track.stop());
  }, []);

  async function startRecording() {
    if (requesting || recorder.current) return;
    const request = ++permissionRequest.current;
    setRequesting(true);
    setError(null);
    setInterruptionSec(null);
    function release() {
      if (timer.current) clearTimeout(timer.current);
      captions.stop();
      recorder.current = null;
      stream.current?.getTracks().forEach((track) => track.stop());
      stream.current = null;
    }
    try {
      const source = await openResponseStream(() => request !== permissionRequest.current);
      if (request !== permissionRequest.current) {
        source.getTracks().forEach((track) => track.stop());
        return;
      }
      stream.current = source;
      recorder.current = recordResponse(source, (result) => {
        release();
        setMedia(result);
        setPhase("done");
      }, (message) => {
        release();
        setError(message);
        setPhase("ready");
      });
      const started = performance.now();
      captions.start(source);
      setPhase("typing-before");
      timer.current = setTimeout(() => {
        setInterruptionSec((performance.now() - started) / 1000);
        setPhase("interrupted");
      }, 8000);
    } catch (err) {
      if (request !== permissionRequest.current) return;
      release();
      setError(err instanceof Error ? err.message : "Microphone unavailable.");
    } finally {
      if (request === permissionRequest.current) setRequesting(false);
    }
  }
  function handleResume() { setPhase("typing-after"); }
  function finishRecording() {
    if (timer.current) clearTimeout(timer.current);
    captions.stop();
    recorder.current?.stop();
  }
  return (
    <Card className="flex flex-col p-6 sm:p-8">
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Badge variant="amber" size="sm">
          Interruption pressure
        </Badge>
      </div>
      <p className="font-display text-xl leading-snug text-ink">{prompt}</p>

      <div className="relative mt-5 min-h-[120px] rounded-xl border border-line bg-paper p-4">
        <fieldset disabled={requesting} className="min-w-0">
          <LiveCaptions captions={captions} phase={phase === "ready" ? "ready" : phase === "done" ? "recorded" : "recording"} />
        </fieldset>

        <AnimatePresence>
          {phase === "interrupted" && (
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
              className="mt-4 flex items-center justify-between gap-3 rounded-lg border border-amber/50 bg-amber-soft px-4 py-3"
            >
              <div className="flex items-center gap-2">
                <Zap size={14} className="text-amber-ink" />
                <p className="text-sm font-medium text-amber-ink">
                  Interviewer interrupts: &ldquo;Can you clarify that for a beginner?&rdquo;
                </p>
              </div>
              <Button size="sm" variant="dark" onClick={handleResume}>
                Resume answering
              </Button>
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      {error && <p role="alert" className="mt-3 text-sm text-rose-ink">{error}</p>}
      <div className="mt-5 flex justify-end">
        <AnimatePresence mode="wait">
          {phase === "ready" && (
            <motion.div key="start" initial={{ opacity: 0 }} animate={{ opacity: 1 }}>
              <Button size="lg" disabled={requesting} onClick={startRecording}>
                <Mic size={16} />
                {requesting ? "Connecting microphone…" : "Start answering"}
              </Button>
            </motion.div>
          )}
          {phase === "typing-after" && <Button size="lg" variant="outline" onClick={finishRecording}>End response</Button>}
          {phase === "done" && (
            <motion.div key="submit" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}>
              <Button
                size="lg"
                disabled={!media || interruptionSec === null}
                onClick={() => media && interruptionSec !== null &&
                  onSubmit({ ...media, liveTranscript: captions.transcript || undefined }, interruptionSec)}
              >
                Submit response
                <ArrowRight size={16} />
              </Button>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </Card>
  );
}
