const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const ts = require("typescript");

// Load the application services with an isolated network transport and clock.
function services(responses) {
  const requests = [], modules = {};
  function load(name) {
    if (modules[name]) return modules[name];
    const source = readFileSync(join(__dirname, "..", name.slice(2) + ".ts"), "utf8");
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    });
    const exports = modules[name] = {};
    const fetch = async (url, init) => {
      requests.push([init.method || "GET", new URL(url).pathname]);
      const response = responses.shift();
      if (!response) throw new Error("Unexpected request");
      return Response.json(response.body, { status: response.status ?? 200 });
    };
    new Function("exports", "require", "fetch", "setTimeout", outputText)(exports, load, fetch, fn => fn());
    return exports;
  }
  const session = load("@/services/sessionService");
  const analysis = load("@/services/analysisService");
  return { requests, session, analysis, mapper: load("@/lib/signalMapper") };
}

test("clarity is independently verified and missing visual evidence is never replaced by a perfect posture score", () => {
  const { mapper } = services([]);
  const sample = {
    quality: { audio_ok: true, video_ok: false },
    fused: { fluency: .66, structure: .5 }, acoustic: { wpm: 120 },
    content: { clarity: .75, review: { clarity: { score: .75, reason: "One idea", proof: "a key", fix: "Give an example" } } },
    visual: { head_down: 0 }, transcript: { text: "I use a key to identify a row." },
  };
  const mapped = mapper.signalBundleToAttemptAnalysis(sample, "example");
  assert.equal(mapped.communication.fluency, 66);
  assert.equal(mapped.communication.clarity, 75);
  assert.equal(mapped.feedback.clarity.proof, "a key");
  assert.equal(mapped.visual.posture, null);
  sample.content.review.clarity.proof = "fabricated quote";
  assert.equal(mapper.signalBundleToAttemptAnalysis(sample, "example").feedback.clarity, undefined);
});

test("missing or insufficient landmark evidence leaves measurements unavailable", () => {
  const { outputText } = ts.transpileModule(readFileSync(join(__dirname, "../lib/recordedVision.ts"), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } });
  const vision = {};
  new Function("exports", outputText)(vision);
  const times = vision.sampleTimes(20);
  assert.ok(times.length > 5 && times.every(t => t >= 0 && t < 20));
  assert.equal(vision.measureCamera(times.map(time => ({time}))), null);
  assert.equal(vision.measureCamera([]), null);
});

test("hand tracking distinguishes stationary pixel patches, measured movement and missing frames", () => {
  const source = readFileSync(join(__dirname, "../public/recorded-vision.worker.js"), "utf8");
  const match = new Function("self", source + "\nreturn matchHand;")({});
  const frame = offset => ({ width: 64, height: 64,
    data: Uint8Array.from({ length: 64 * 64 * 4 }, (_, i) => (Math.floor(i / 4) - offset) & 255) });
  const points = offset => Array.from({ length: 21 }, (_, i) => ({
    x: (10 + (i % 7) * 4 + offset) / 64, y: (12 + Math.floor(i / 7) * 12) / 64,
  }));
  assert.equal(match(frame(0), frame(0), points(0), points(3)), false);
  assert.equal(match(frame(0), frame(3), points(0), points(3)), true);
  assert.equal(match(null, frame(3), points(0), points(3)), null);
});

test("mapped transcript keeps word timings and the stored answer intact", () => {
  const { mapper } = services([]);
  const sample = {
    quality: { audio_ok: true }, fused: { fluency: .66 }, acoustic: { wpm: 130 },
    transcript: { text: "A table.A key.", words: [{ word: ".A", start_sec: 2, end_sec: 2.2 }] },
  };
  const result = mapper.signalBundleToAttemptAnalysis(sample, "round");
  assert.equal(result.transcript, "A table. A key.");
  assert.deepEqual(result.wordTimestamps, [{ word: "A", start_sec: 2, end_sec: 2.2 }]);
  assert.equal(sample.transcript.text, "A table.A key.");
  assert.equal(sample.transcript.words[0].word, ".A");
});

test("retrying a review only posts to the existing saved attempt", async () => {
  const { analysis, requests } = services([{ body: {
    quality: { audio_ok: true }, fused: { fluency: .66 }, acoustic: { wpm: 130 },
    content: { validation_status: "llm_reviewed", clarity: .75 },
  } }]);
  const result = await analysis.retryAnswerReview("session", "round");
  assert.equal(result.communication.clarity, 75);
  assert.deepEqual(requests, [["POST", "/v1/sessions/session/attempts/round/review"]]);
});

test("resume after a transient service error keeps polling the existing attempt", async () => {
  const { session, requests } = services([
    { status: 503, body: { detail: "Restarting" } },
    { body: { analysis_status: "queued" } },
    { body: { analysis_status: "complete", metrics: {} } },
  ]);
  const states = [];
  const result = await session.waitForAttemptComplete("session", "round", 10000, {
    signal: new AbortController().signal, onPoll: state => states.push(state),
  });
  assert.deepEqual(states, ["reconnecting", "queued"]);
  assert.equal(result.analysis_status, "complete");
  assert.ok(requests.every(([method, path]) => method === "GET" && path === "/v1/sessions/session/attempts/round"));
});

test("reopening a queued response never repeats the upload or submission", async () => {
  const { analysis, requests } = services([
    { body: { analysis_status: "queued" } },
    { body: { analysis_status: "failed", analysis_error: { message: "Please record again" } } },
  ]);
  await assert.rejects(analysis.analyzeInterviewAttempt({
    sessionId: "session", attemptId: "round", alreadyUploaded: true,
    signal: new AbortController().signal, onUploaded: assert.fail, onStep: () => {},
  }), /Please record again/);
  assert.deepEqual(requests.map(r => r[0]), ["GET", "GET"]);
});

test("leaving the interview stops polling and an authorization error surfaces immediately", async () => {
  const { session, requests } = services([{ status: 401, body: { detail: "Sign in again" } }]);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(session.waitForAttemptComplete("s", "a", 10000, {
    signal: controller.signal, onPoll: assert.fail,
  }), { name: "AbortError" });
  assert.equal(requests.length, 0);
  await assert.rejects(session.waitForAttemptComplete("s", "a"), /Sign in again/);
  assert.equal(requests.length, 1);
});
