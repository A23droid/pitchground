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
  return { requests, session, analysis };
}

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
