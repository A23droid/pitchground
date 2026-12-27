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
  modules["@/lib/auth"] = { getAuth: () => ({ learnerId: "profile-test" }) };
  return { requests, session, analysis, mapper: load("@/lib/signalMapper"), learner: load("@/services/learnerService"),
    structureProgress: load("@/lib/structureProgress").structureProgress };
}

test("structure chart uses only measured scores and describes the observed change", () => {
  const { structureProgress } = services([]);
  const chart = (...scores) => structureProgress(scores.map((structure, i) => ({ structure, sessionLabel: "S" + (i + 1) })));
  assert.match(chart().description, /Complete a recorded session/);
  assert.match(chart(null).description, /No structure score/);
  assert.equal(chart(0, null).description, "Your latest structure score was 0/100.");
  assert.deepEqual(chart(60, null, 75).points.map(p => p.sessionLabel), ["S1", "S3"]);
  assert.match(chart(60, null, 75).description, /15 points higher/);
  assert.match(chart(80, 79).description, /1 point lower/);
  assert.match(chart(68, 68).description, /matched/);
});

test("new guests see a neutral start action and no invented measurements", async () => {
  const { learner } = services([{ body: { display_name: "Guest learner", sessions_completed: 0,
    scored_sessions: 0, streak_days: 0, progress: [], pressure_drops: [], dimensions: [],
    language_scores: [], recent_sessions: [], recommendation: null } }]);
  const profile = await learner.getLearnerProfile();
  assert.equal(profile.recommendedNext.title, "Start training");
  assert.equal(profile.recommendedNext.weakness, "");
  for (const key of ["progress", "strengths", "weaknesses", "pressurePatterns", "languagePatterns"]) {
    assert.deepEqual(profile[key], []);
  }
});

test("incomplete analysis never becomes an overall score, and a verified zero is retained", () => {
  const { mapper } = services([]);
  const bundle = { quality: { audio_ok: true }, acoustic: { wpm: 184 },
    fused: { fluency: .985, composure: .906, language_stability: 1 }, overall_score: null };
  assert.equal(mapper.signalBundleToAttemptAnalysis(bundle, "a").overallScore, null);
  assert.equal(mapper.signalBundleToAttemptAnalysis({ ...bundle, overall_score: undefined }, "a").overallScore, null);
  assert.equal(mapper.signalBundleToAttemptAnalysis({ ...bundle, overall_score: 0 }, "a").overallScore, 0);
});

test("a stale score or recommendation cannot override a profile with no scored sessions", async () => {
  const { learner } = services([{ body: {
    display_name: "Learner", sessions_completed: 1, scored_sessions: 0, streak_days: 1,
    dimensions: [], progress: [], pressure_drops: [], language_scores: [],
    recommendation: { weakness: "structure", mode: "impromptu", reason: "Stale recommendation" },
    recent_sessions: [{ id: "a", phase: "completed", metrics_verified: true, overall_score: 96, score_delta: 5 }],
  } }]);
  const [profile, sessions] = await Promise.all([learner.getLearnerProfile(), learner.getRecentSessions()]);
  assert.equal(profile.recommendedNext.title, "Continue training");
  assert.equal(sessions[0].overallScore, null);
  assert.equal(sessions[0].scoreDelta, null);
});

test("only verified delivery data and recurring recommendations populate the profile", async () => {
  const data = { display_name: "Learner", sessions_completed: 2, scored_sessions: 2, streak_days: 1,
    progress: [], pressure_drops: [], dimensions: [{ id: "content", score: 20, n: 1 }],
    language_scores: [{ language: "hi", score: 100 }, { language: "en", score: 42, sessions: 2, basis: "fluency_structure" }],
    recommendation: { weakness: "fluency", mode: "impromptu", reason: "Fluency fell in two recent sessions." },
    recent_sessions: [
      { id: "a", phase: "completed", metrics_verified: true, overall_score: 0, score_delta: 0 },
      { id: "b", phase: "completed", metrics_verified: true, overall_score: null, score_delta: 12 },
      { id: "c", phase: "pressure_recording", metrics_verified: true, overall_score: 91, score_delta: 8 },
    ] };
  const { learner } = services([{ body: data }, { body: { ...data, recommendation: null } }]);
  const [profile, sessions] = await Promise.all([learner.getLearnerProfile(), learner.getRecentSessions()]);
  assert.deepEqual(profile.languagePatterns, [{ language: "English", level: "Needs work", score: 42 }]);
  assert.equal(profile.recommendedNext.href, "/impromptu");
  assert.equal(profile.recommendedNext.weakness, "Fluency");
  assert.deepEqual(sessions.map(s => [s.status, s.overallScore, s.scoreDelta]),
    [["completed", 0, 0], ["completed", null, null], ["in-progress", null, null]]);
  assert.equal(sessions[1].primaryWeakness, "Analysis incomplete");
  assert.equal(sessions[2].primaryWeakness, "In progress");
  const neutral = await learner.getLearnerProfile();
  assert.equal(neutral.recommendedNext.weakness, "");
  assert.equal(neutral.recommendedNext.href, "/start");
});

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
