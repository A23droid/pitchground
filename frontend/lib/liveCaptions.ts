// Browser-only feedback. Never feed these provisional words or timings to scoring.
export type CaptionState = {
  text: string;
  interim: string;
  status: "listening" | "off" | "unsupported" | "blocked" | "unavailable";
  pause?: { seconds: number; ongoing: boolean };
};

type Update = (patch: Partial<CaptionState>) => void;
type Recognizer = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: { results: SpeechRecognitionResultList }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(track: MediaStreamTrack): void;
  abort(): void;
};
type RecognitionConstructor = new () => Recognizer;

function recognitionAPI() {
  const browser = window as Window & {
    SpeechRecognition?: RecognitionConstructor;
    webkitSpeechRecognition?: RecognitionConstructor;
  };
  return browser.SpeechRecognition ?? browser.webkitSpeechRecognition;
}

export const supportsCaptions = () => Boolean(recognitionAPI());

export function captionLanguage(language?: string) {
  if (language === "Hindi" || language === "hi") return "hi-IN";
  if (language === "Malayalam" || language === "ml") return "ml-IN";
  // The browser accepts just one language. For a mixed response use a supported
  // device language for the preview. The submitted audio still uses auto detection.
  if (language === "Mixed" && /^(hi|ml|en)(-|$)/i.test(navigator.language)) return navigator.language;
  return "en-IN";
}

// Display only. Evidence and timing always refer to the untouched transcript.
export function readableTranscript(text: string) {
  return text.replace(/\p{L}{2}[.!?](?=[A-Z])|[।॥](?=\S)/gu, "$& ");
}

export function isFiller(word: string) {
  return /^(?:u+h*m+|[uae]+h+|e+r+m*|h+m+|m{2,}|अं+|उम+|आह+|हम्म+|अह+|അം+|ആഹ്|ഉം+)$/iu.test(word);
}

function listen(track: MediaStreamTrack, language: string | undefined, update: Update) {
  const Recognition = recognitionAPI();
  if (!Recognition) {
    update({ status: "unsupported" });
    return;
  }

  let current: Recognizer | undefined;
  let restart: number | undefined;
  let priorText = "";
  let emptyStarts = 0;
  function stop() {
    window.clearTimeout(restart);
    if (!current) return;
    current.onresult = current.onerror = current.onend = null;
    try { current.abort(); } catch { /* Already closed by the browser. */ }
    current = undefined;
  }

  const begin = () => {
    if (track.readyState !== "live") return;
    try {
      const recognition = new Recognition();
      current = recognition;
      recognition.lang = captionLanguage(language);
      recognition.continuous = true;
      recognition.interimResults = true;
      const started = performance.now();
      let text = priorText;
      let interim = "";
      recognition.onresult = ({ results }) => {
        if (current !== recognition) return;
        // Interim results are revisions. Rebuild the current recognition session
        // instead of appending each new version of a phrase.
        const spoken = [priorText];
        const partial: string[] = [];
        for (const result of Array.from(results)) {
          (result.isFinal ? spoken : partial).push(result[0].transcript.trim());
        }
        text = spoken.join(" ").trim();
        interim = partial.join(" ").trim();
        update({ text, interim });
      };
      recognition.onerror = ({ error }) => {
        if (current !== recognition || error === "no-speech") return;
        stop();
        update({ status: error === "not-allowed" || error === "service-not-allowed" ? "blocked" : "unavailable" });
      };
      recognition.onend = () => {
        if (current !== recognition) return;
        current = undefined;
        // Some engines end a continuous session after a long pause.
        emptyStarts = performance.now() - started < 1500 && text === priorText && !interim ? emptyStarts + 1 : 0;
        if (emptyStarts >= 3) {
          update({ status: "unavailable" });
          return;
        }
        priorText = [text, interim].join(" ").trim();
        restart = window.setTimeout(begin, 300);
      };
      // Older implementations ignore this argument and use the default mic.
      recognition.start(track);
    } catch {
      stop();
      update({ status: "unavailable" });
    }
  };
  begin();
  return stop;
}

// Measure quiet gaps from the microphone independently of recognition latency.
// The display gate adapts to ambient noise. These are not scored speech pauses.
export function pauseMonitor(update: Update) {
  let floor: number | undefined;
  let voicedFrames = 0;
  let heardVoice = false;
  let quietSince: number | undefined;
  let displayed = 0;
  return (samples: Float32Array, time: number) => {
    let power = 0;
    for (const sample of samples) power += sample * sample;
    const rms = Math.sqrt(power / samples.length);
    floor = Math.min(rms, (floor ?? rms) * 1.01 + 0.00001);
    const active = rms > Math.max(0.003, Math.min(0.025, floor * 2.5));
    voicedFrames = active ? voicedFrames + 1 : 0;
    if (voicedFrames >= 2) {
      if (displayed && quietSince !== undefined) {
        update({ pause: { seconds: time - quietSince, ongoing: false } });
      }
      quietSince = undefined;
      heardVoice = true;
      displayed = 0;
    } else if (heardVoice && !active) {
      quietSince ??= time;
      const elapsed = time - quietSince;
      if (elapsed >= 0.6 && elapsed - displayed >= 0.1) {
        displayed = elapsed;
        update({ pause: { seconds: elapsed, ongoing: true } });
      }
    }
  };
}

export function startCaptions(stream: MediaStream, language: string | undefined, enabled: boolean, update: Update) {
  const track = stream.getAudioTracks()[0];
  let context: AudioContext | undefined;
  let timer: number | undefined;
  let stopListening: (() => void) | undefined;
  function stop() {
    track.removeEventListener("ended", stop);
    window.removeEventListener("pagehide", stop);
    stopListening?.();
    window.clearInterval(timer);
    if (context) void context.close().catch(() => {});
    context = undefined;
  }
  track.addEventListener("ended", stop);
  window.addEventListener("pagehide", stop);
  if (enabled) stopListening = listen(track, language, update);
  try {
    const audio = new AudioContext();
    context = audio;
    const analyser = audio.createAnalyser();
    audio.createMediaStreamSource(stream).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    const measure = pauseMonitor(update);
    if (audio.state === "suspended") void audio.resume().catch(() => {});
    timer = window.setInterval(() => {
      if (audio.state !== "running" || track.muted || !track.enabled) return;
      analyser.getFloatTimeDomainData(samples);
      measure(samples, audio.currentTime);
    }, 40);
  } catch {
    // Browser captions and recording still work without Web Audio.
    if (context) void context.close().catch(() => {});
    context = undefined;
  }
  return stop;
}
