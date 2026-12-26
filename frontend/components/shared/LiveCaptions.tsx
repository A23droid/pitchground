"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Captions, Pause } from "lucide-react";
import { captionLanguage, isFiller, startCaptions, supportsCaptions, type CaptionState } from "@/lib/liveCaptions";

const subscribe = () => () => {};
const initial: CaptionState = { text: "", interim: "", status: "listening" };
const preference = "pitchground-captions";

export function useLiveCaptions(language?: string) {
  const supported = useSyncExternalStore(subscribe, supportsCaptions, () => false);
  const [enabled, setEnabled] = useState(() => {
    try { return sessionStorage.getItem(preference) !== "off"; } catch { return true; }
  });
  const [preview, setPreview] = useState(initial);
  const cleanup = useRef<(() => void) | undefined>(undefined);
  const stop = useCallback(() => {
    cleanup.current?.();
    cleanup.current = undefined;
  }, []);
  useEffect(() => stop, [stop]);

  function start(stream: MediaStream) {
    stop();
    setPreview({ ...initial, status: enabled ? "listening" : "off" });
    try {
      cleanup.current = startCaptions(stream, language, enabled, (patch) => {
        setPreview((previous) => ({ ...previous, ...patch }));
      });
    } catch {
      // Optional browser features must never prevent the recorder from starting.
      setPreview({ ...initial, status: "unavailable" });
    }
  }

  function toggle(checked: boolean) {
    setEnabled(checked);
    // Remember only the preference, never the words or audio.
    try { sessionStorage.setItem(preference, checked ? "on" : "off"); } catch { /* Private browsing. */ }
  }

  return { supported, enabled, toggle, preview, start, stop, language,
    transcript: [preview.text, preview.interim].join(" ").trim() };
}

function HighlightedWords({ text }: { text: string }) {
  return text.split(/([\p{L}\p{M}]+)/u).map((part, index) => isFiller(part)
    ? <mark className="rounded bg-amber-soft px-0.5 font-semibold text-amber-ink underline decoration-amber decoration-2 underline-offset-4" key={index}>{part}</mark>
    : part);
}

const fallback = {
  off: "Live captions are off.",
  unsupported: "This browser doesn’t support live captions.",
  blocked: "Browser speech recognition is blocked.",
  unavailable: "Live captions are temporarily unavailable.",
};

export function LiveCaptions({ captions, phase, compact = false }: {
  captions: ReturnType<typeof useLiveCaptions>;
  phase: "ready" | "recording" | "recorded";
  compact?: boolean;
}) {
  const { supported, enabled, toggle, preview, language, transcript } = captions;
  const { text, interim, pause, status } = preview;
  const scroll = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const recording = phase === "recording";
  useEffect(() => {
    if (phase === "ready" || !transcript) follow.current = true;
    if (scroll.current && follow.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [transcript, phase]);

  if (phase === "ready") {
    return supported ? (
      <label className="flex cursor-pointer items-start gap-2.5">
        <input type="checkbox" checked={enabled} onChange={(event) => toggle(event.target.checked)}
          className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer accent-teal" />
        <span>
          <span className="block text-sm font-semibold text-ink">Live captions</span>
          <span className="mt-1 block text-xs leading-relaxed text-ink-soft">
            See your words as you speak. Your browser may send audio to its speech service.
            {language === "Mixed" && " Mixed-language captions may miss some words."}
          </span>
        </span>
      </label>
    ) : (
      <p className="text-sm leading-relaxed text-ink-soft">{fallback.unsupported} You can still record and get a transcript after analysis.</p>
    );
  }

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-semibold text-teal">
        <span className="flex items-center gap-1.5">
          <Captions size={16} aria-hidden />
          {recording ? (status === "listening" ? "Live captions" : "Recording") : (transcript ? "Transcript preview" : "Response recorded")}
        </span>
        {pause && (
          <span className="inline-flex items-center gap-1 rounded-full bg-lavender px-2 py-1 text-lavender-ink">
            <Pause size={11} aria-hidden />
            {recording && pause.ongoing ? "Pause" : "Last pause"} {pause.seconds.toFixed(1)} s
          </span>
        )}
      </div>
      {transcript ? (
        <div ref={scroll} lang={captionLanguage(language)}
          onScroll={({ currentTarget }) => {
            follow.current = currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight < 32;
          }}
          className={`mt-2 overflow-y-auto pr-1 font-medium text-ink [overflow-wrap:anywhere] ${compact ? "max-h-24 text-base leading-6" : "max-h-48 text-lg leading-8 sm:text-xl sm:leading-9"}`}>
          <span aria-live="polite"><HighlightedWords text={text} /></span>
          {interim && <span className="text-teal">{text && " "}<HighlightedWords text={interim} /></span>}
          {recording && status === "listening" && <span aria-hidden className="ml-1 inline-block h-[1em] w-0.5 animate-pulse-soft align-middle bg-teal" />}
        </div>
      ) : recording && status === "listening" ? (
        <p role="status" className="mt-3 text-base text-ink-soft">Listening…</p>
      ) : null}
      {recording && status !== "listening" ? (
        <p role="status" className="mt-2 text-sm leading-relaxed text-ink-soft">{fallback[status]} Your recording will still be transcribed after submission.</p>
      ) : !compact && (
        <p className="mt-3 text-xs leading-relaxed text-ink-soft">
          {recording ? "Fillers heard by your browser are highlighted. Pauses follow your mic level."
            : "Your recording is ready. Final feedback uses the recorded audio."}
        </p>
      )}
    </div>
  );
}
