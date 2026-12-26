"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { Camera, CameraOff, Mic, Timer as TimerIcon, ArrowRight } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Badge } from "@/components/ui/Badge";
import { cn } from "@/lib/utils";
import type { RoundQuestion } from "@/lib/types";
import { stopSpeechPlayback } from "@/lib/opponentSpeech";
import { LiveCaptions, useLiveCaptions } from "@/components/shared/LiveCaptions";
import { openResponseStream, recordResponse, type ResponseRecorder } from "@/lib/recordResponse";

export interface RecordingSubmitPayload {
  audioBlob: Blob;
  videoBlob?: Blob | null;
  transcript?: string;
  /** Browser-only preview for the waiting screen, never used for scoring. */
  liveTranscript?: string;
}

export function RecordingPanel({
  question,
  language,
  onSubmit,
}: {
  question: RoundQuestion;
  language?: string;
  onSubmit: (payload: RecordingSubmitPayload) => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const mediaRecorderRef = useRef<ResponseRecorder | null>(null);
  const captions = useLiveCaptions(language);
  const attachedVideo = useCallback((node: HTMLVideoElement | null) => {
    videoRef.current = node;
    if (node && streamRef.current) { node.srcObject = streamRef.current; void node.play().catch(() => {}); }
  }, []);

  const [cameraState, setCameraState] = useState<"pending" | "live" | "unavailable">("pending");
  const [phase, setPhase] = useState<"ready" | "recording" | "recorded">("ready");
  const [error, setError] = useState<string | null>(null);
  const [microphoneReady, setMicrophoneReady] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState(question.timeLimitSeconds ?? 0);
  const [audioBlob, setAudioBlob] = useState<Blob | null>(null);
  const [videoBlob, setVideoBlob] = useState<Blob | null>(null);

  useEffect(() => {
    let cancelled = false;

    openResponseStream(() => cancelled).then((stream) => {
      if (cancelled) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      setMicrophoneReady(true);
      if (videoRef.current) videoRef.current.srcObject = stream;
      setCameraState(stream.getVideoTracks().length ? "live" : "unavailable");
    }).catch((err) => {
      if (cancelled) return;
      setCameraState("unavailable");
      setError(err instanceof Error ? err.message : "Microphone unavailable.");
    });

    return () => {
      cancelled = true;
      mediaRecorderRef.current?.dispose();
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (cameraState === "live" && streamRef.current && videoRef.current && !videoRef.current.srcObject) {
      videoRef.current.srcObject = streamRef.current;
    }
  }, [cameraState]);

  function finishRecording() {
    captions.stop();
    mediaRecorderRef.current?.stop();
  }

  function startRecording() {
    if (mediaRecorderRef.current) return;
    stopSpeechPlayback();
    setError(null);
    setSecondsLeft(question.timeLimitSeconds ?? 0);
    setAudioBlob(null);
    setVideoBlob(null);
    const stream = streamRef.current;
    if (!stream) {
      setError("Microphone unavailable. Allow microphone access and try again.");
      return;
    }
    stream.getAudioTracks().forEach((track) => { track.enabled = true; });
    try {
      mediaRecorderRef.current = recordResponse(stream, (media) => {
        captions.stop();
        mediaRecorderRef.current = null;
        setAudioBlob(media.audioBlob);
        setVideoBlob(media.videoBlob);
        setPhase("recorded");
      }, (message) => {
        captions.stop();
        mediaRecorderRef.current = null;
        setError(message);
        setPhase("ready");
      });
      captions.start(stream);
      setPhase("recording");
    } catch (err) {
      setPhase("ready");
      setError(err instanceof Error ? err.message : "Recording failed. Please retry.");
    }
  }

  useEffect(() => {
    if (phase !== "recording" || !question.timeLimitSeconds) return;
    if (secondsLeft <= 0) {
      finishRecording();
      return;
    }
    const t = setTimeout(() => setSecondsLeft((s) => s - 1), 1000);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, secondsLeft]);

  const timerPct = question.timeLimitSeconds ? (secondsLeft / question.timeLimitSeconds) * 100 : 100;
  const timerDanger = question.timeLimitSeconds ? secondsLeft <= 5 : false;

  return (
    <div className="grid grid-cols-1 gap-4 sm:gap-5 lg:grid-cols-[1fr_1.15fr]">
      <Card className="relative flex flex-col overflow-hidden p-0">
        <div className="relative aspect-[4/3] w-full overflow-hidden bg-teal lg:aspect-auto lg:min-h-[280px] lg:flex-1">
          <video
            ref={attachedVideo}
            autoPlay
            muted
            playsInline
            className={cn("h-full w-full scale-x-[-1] object-cover", cameraState !== "live" && "hidden")}
          />
          {cameraState !== "live" && (
            <div className="flex h-full w-full flex-col items-center justify-center gap-3 bg-gradient-to-br from-teal to-[#0c231f] text-white">
              <div className="flex h-14 w-14 items-center justify-center rounded-full bg-white/10 sm:h-16 sm:w-16">
                <CameraOff size={20} />
              </div>
              <p className="text-xs text-white/70">
                {cameraState === "pending" ? "Requesting camera…" : "Mic only, continuing without camera"}
              </p>
            </div>
          )}

          <div className="absolute left-2.5 top-2.5 flex items-center gap-1.5 sm:left-3 sm:top-3">
            {phase === "recording" && (
              <span className="flex items-center gap-1.5 rounded-full bg-black/50 px-2.5 py-1 text-[11px] font-medium text-white backdrop-blur-sm sm:px-3 sm:text-xs">
                <span className="h-1.5 w-1.5 animate-pulse-soft rounded-full bg-rose" />
                Recording
              </span>
            )}
            <span className="flex items-center gap-1 rounded-full bg-black/40 px-2 py-1 text-[11px] text-white/80 backdrop-blur-sm">
              <Camera size={10} />
              {cameraState === "live" ? "Live" : "Mic"}
            </span>
          </div>

          {question.timeLimitSeconds && (
            <div className="absolute right-2.5 top-2.5 sm:right-3 sm:top-3">
              <span
                className={cn(
                  "flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-xs font-semibold backdrop-blur-sm",
                  timerDanger ? "bg-rose text-white" : "bg-black/40 text-white",
                )}
              >
                <TimerIcon size={11} />
                {String(Math.max(secondsLeft, 0)).padStart(2, "0")}s
              </span>
            </div>
          )}
        </div>

        {question.timeLimitSeconds && (
          <div className="h-1 w-full shrink-0 bg-black/10">
            <motion.div
              className={cn("h-full", timerDanger ? "bg-rose" : "bg-amber")}
              animate={{ width: `${timerPct}%` }}
              transition={{ duration: 1, ease: "linear" }}
            />
          </div>
        )}
      </Card>

      <Card className="flex flex-col p-4 sm:p-6">
        <div className="mb-3 flex flex-wrap items-center gap-2 sm:mb-4">
          <Badge variant={question.round === "baseline" ? "outline" : "amber"} size="sm">
            {question.round === "baseline"
              ? "Baseline round"
              : question.round === "pressure"
                ? "Pressure round"
                : question.round === "replay"
                  ? "Failure replay"
                  : "Retry"}
          </Badge>
          {question.timeLimitSeconds && (
            <Badge variant="rose" size="sm">
              {question.timeLimitSeconds}s limit
            </Badge>
          )}
        </div>

        <p className="font-display text-lg leading-snug text-ink sm:text-xl">{question.prompt}</p>

        <div className="mt-4 min-w-0 flex-1 rounded-xl border border-line bg-paper p-3 sm:mt-5 sm:p-4">
          <LiveCaptions captions={captions} phase={phase} />
          {error && <p role="alert" className="mt-2 text-sm text-rose-ink">{error}</p>}
        </div>

        <div className="mt-4 flex justify-end sm:mt-5">
          <AnimatePresence mode="wait">
            {phase === "ready" && (
              <motion.div key="start" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="w-full sm:w-auto">
                <Button size="lg" disabled={!microphoneReady} onClick={startRecording} className="w-full sm:w-auto">
                  <Mic size={16} />
                  Start answering
                </Button>
              </motion.div>
            )}
            {phase === "recording" && (
              <motion.div key="stop" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="w-full sm:w-auto">
                <Button size="lg" variant="outline" onClick={finishRecording} className="w-full sm:w-auto">
                  End response
                </Button>
              </motion.div>
            )}
            {phase === "recorded" && (
              <motion.div key="submit" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className="w-full sm:w-auto">
                <Button size="sm" variant="outline" onClick={startRecording} className="mb-2 mr-2">Record again</Button>
                <Button
                  size="lg"
                  disabled={!audioBlob}
                  onClick={() =>
                    audioBlob &&
                    onSubmit({
                      audioBlob,
                      videoBlob,
                      liveTranscript: captions.transcript || undefined,
                    })
                  }
                  className="w-full sm:w-auto"
                >
                  Submit response
                  <ArrowRight size={16} />
                </Button>
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      </Card>
    </div>
  );
}
