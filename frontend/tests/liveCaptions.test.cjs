// Browser APIs are simulated only for these lifecycle and event contract tests.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

function load(name, globals) {
  const source = readFileSync(join(__dirname, "../lib", name + ".ts"), "utf8");
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, { exports, Blob, performance, ...globals });
  return exports;
}

function browser() {
  const recognizers = [];
  class Recognition {
    start(track) { this.track = track; recognizers.push(this); }
    abort() { this.aborted = true; }
  }
  const window = Object.assign(new EventTarget(), {
    webkitSpeechRecognition: Recognition,
    setTimeout(fn) { this.restart = fn; },
    clearTimeout() { this.restart = undefined; },
    clearInterval() {},
  });
  const track = Object.assign(new EventTarget(), { readyState: "live" });
  const stream = { getAudioTracks: () => [track] };
  const preview = {};
  const api = load("liveCaptions", { window, navigator: { language: "ml-IN" } });
  const start = (enable = true) => api.startCaptions(stream, "Hindi", enable, patch => Object.assign(preview, patch));
  return { ...api, window, track, start, preview, recognizers };
}

function words(transcript, isFinal = false) {
  return { 0: { transcript }, isFinal };
}

test("joined sentences display legibly without breaking initials, domains or numbers", () => {
  const { readableTranscript } = browser();
  assert.equal(readableTranscript("table.A key.For  example."), "table. A key. For  example.");
  assert.equal(readableTranscript("U.S.A. example.com 1.23"), "U.S.A. example.com 1.23");
  assert.equal(readableTranscript("है।फिर"), "है। फिर");
});

test("recognizer follows the selected language and replaces provisional words without duplicating them", () => {
  const b = browser();
  const stop = b.start();
  const first = b.recognizers[0];
  assert.equal(first.track, b.track);
  assert.equal(first.interimResults, true);
  assert.equal(first.continuous, true);
  assert.equal(first.lang, "hi-IN");
  assert.equal(b.captionLanguage("Malayalam"), "ml-IN");
  assert.equal(b.captionLanguage("English"), "en-IN");
  assert.equal(b.captionLanguage("Mixed"), "ml-IN");
  first.onresult({ results: [words("मेरा")] });
  first.onresult({ results: [words("मेरा जवाब", true), words("उम")] });
  assert.equal(b.preview.text, "मेरा जवाब");
  assert.equal(b.preview.interim, "उम");
  first.onend();
  b.window.restart();
  const next = b.recognizers[1];
  next.onresult({ results: [words("हाँ")] });
  assert.equal(b.preview.text, "मेरा जवाब उम");
  assert.equal(b.preview.interim, "हाँ");
  const late = next.onresult;
  stop();
  assert.equal(next.aborted, true);
  late({ results: [words("late")] });
  assert.equal(b.preview.interim, "हाँ");
});

test("recognition never starts when disabled, missing or blocked and cannot restart after stop", () => {
  const b = browser();
  b.start(false)();
  assert.equal(b.recognizers.length, 0);
  const stop = b.start();
  b.recognizers[0].onend();
  stop();
  assert.equal(b.window.restart, undefined);
  b.start();
  b.recognizers[1].onerror({ error: "not-allowed" });
  assert.equal(b.preview.status, "blocked");
  assert.equal(b.recognizers[1].onend, null);
  delete b.window.webkitSpeechRecognition;
  b.start()();
  assert.equal(b.preview.status, "unsupported");
});

test("only observed filler tokens get highlighted", () => {
  const { isFiller } = browser();
  for (const token of ["Um", "ummm", "ahh", "uh", "hmm", "erm", "आह", "ഉം"]) assert.ok(isFiller(token));
  for (const token of ["summer", "humming", "another", "also", "thumb"]) assert.ok(!isFiller(token));
});

test("pause display requires sound before quiet and measures elapsed microphone time", () => {
  const pauses = [];
  const measure = browser().pauseMonitor(({ pause }) => pauses.push(pause));
  const quiet = new Float32Array(100);
  const sound = Float32Array.from(quiet, (_, index) => 0.1 * Math.sin(index));
  measure(quiet, 0);
  measure(quiet, 2);
  assert.equal(pauses.length, 0);
  measure(sound, 3);
  measure(sound, 3.04);
  measure(quiet, 4);
  measure(quiet, 4.2);
  assert.equal(pauses.length, 0);
  measure(quiet, 5);
  assert.equal(pauses[0].ongoing, true);
  assert.equal(pauses[0].seconds, 1);
  measure(sound, 5.2);
  measure(sound, 5.24);
  assert.equal(pauses.at(-1).ongoing, false);
  assert.equal(pauses.at(-1).seconds.toFixed(1), "1.2");
});

function capture(video = true) {
  const recorders = [];
  class MediaStream { constructor(tracks) { this.tracks = tracks; } }
  class MediaRecorder {
    static isTypeSupported() { return true; }
    constructor(source, options) { Object.assign(this, { source, ...options }); recorders.push(this); }
    start() { this.state = "recording"; }
    stop() { this.state = "inactive"; }
    finish() {
      this.ondataavailable({ data: new Blob([this.source.tracks[0].kind]) });
      this.onstop();
    }
  }
  const { recordResponse } = load("recordResponse", { MediaStream, MediaRecorder });
  const ready = [], errors = [];
  const capture = recordResponse({
    getAudioTracks: () => [{ kind: "audio", readyState: "live" }],
    getVideoTracks: () => video ? [{ kind: "video", readyState: "live" }] : [],
  }, media => ready.push(media), message => errors.push(message));
  return { ...capture, recorders, ready, errors };
}

test("camera denial falls back to audio unless the recording screen has closed", async () => {
  const calls = [];
  const mediaDevices = {
    async getUserMedia(options) {
      calls.push(options);
      if (options.video) throw new Error("No camera");
      return "microphone";
    },
  };
  const { openResponseStream } = load("recordResponse", { navigator: { mediaDevices }, DOMException });
  assert.equal(await openResponseStream(() => false), "microphone");
  assert.equal(calls.length, 2);
  await assert.rejects(openResponseStream(() => true), { name: "AbortError" });
  assert.equal(calls.length, 3);
});

test("audio and video are separate files, handed off only after both recorders finish", async () => {
  const c = capture();
  const [mic, camera] = c.recorders;
  assert.ok(camera.videoBitsPerSecond * 360 / 8 < 48 * 1024 ** 2);
  assert.ok(mic.audioBitsPerSecond * 360 / 8 < 16 * 1024 ** 2);
  c.stop();
  c.stop();
  camera.finish();
  assert.equal(c.ready.length, 0);
  mic.finish();
  assert.equal(await c.ready[0].audioBlob.text(), "audio");
  assert.equal(await c.ready[0].videoBlob.text(), "video");
  assert.equal(c.errors.length, 0);
});

test("microphone-only capture succeeds, and interruption or disposal never hands off partial media", () => {
  const audio = capture(false);
  audio.stop();
  audio.recorders[0].finish();
  assert.equal(audio.ready[0].videoBlob, null);
  const interrupted = capture();
  interrupted.recorders[1].onerror();
  assert.equal(interrupted.errors.length, 1);
  assert.equal(interrupted.recorders[0].state, "inactive");
  assert.equal(interrupted.ready.length, 0);
  const cancelled = capture();
  const lateStop = cancelled.recorders[0].onstop;
  cancelled.dispose();
  lateStop();
  assert.equal(cancelled.ready.length, 0);
  assert.equal(cancelled.errors.length, 0);
});
