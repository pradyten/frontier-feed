// Run with: npm test (from scheduler/; plain Node, no packages)
import { test } from "node:test";
import assert from "node:assert/strict";
import worker, { readConfig, workflowsFor, dispatch, run, DispatchError } from "../src/index.js";

// Placeholder crons and names only: the real schedule is private.
const ENV = {
  GH_TOKEN: "test-token",
  GH_REPO: "owner/job-repo",
  JOBS: JSON.stringify({ "0 1 * * *": "submit.yml", "0 2-4 * * *": "collect.yml", "0 5 * * *": ["watchdog.yml", "other.yml"] }),
};
const quiet = () => {};

function fakeFetch(statuses) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    const s = statuses.length > 1 ? statuses.shift() : statuses[0];
    if (s instanceof Error) throw s;
    return { status: s };
  };
  fn.calls = calls;
  return fn;
}

test("config: cron maps to its workflow files; string or list", () => {
  const cfg = readConfig(ENV);
  assert.deepEqual(workflowsFor("0 1 * * *", cfg), ["submit.yml"]);
  assert.deepEqual(workflowsFor("0 5 * * *", cfg), ["watchdog.yml", "other.yml"]);
  assert.equal(cfg.ref, "main");
  assert.equal(readConfig({ ...ENV, GH_REF: "prod" }).ref, "prod");
  assert.deepEqual(readConfig({ ...ENV, JOBS: { "0 1 * * *": "a.yaml" } }).jobs, { "0 1 * * *": ["a.yaml"] });
});

test("config: an unmapped cron throws instead of silently doing nothing", () => {
  assert.throws(() => workflowsFor("0 9 * * *", readConfig(ENV)), DispatchError);
  assert.throws(() => workflowsFor("0  1 * * *", readConfig(ENV)), DispatchError); // spacing matters
});

test("config: missing or malformed settings throw", () => {
  assert.throws(() => readConfig({ ...ENV, GH_TOKEN: "" }), /GH_TOKEN/);
  assert.throws(() => readConfig({ ...ENV, GH_REPO: "no-slash" }), /GH_REPO/);
  assert.throws(() => readConfig({ ...ENV, JOBS: "{not json" }), /JOBS/);
  assert.throws(() => readConfig({ ...ENV, JOBS: "[]" }), /JOBS/);
  assert.throws(() => readConfig({ ...ENV, JOBS: '{"0 1 * * *": "../x.yml"}' }), /JOBS/);
  assert.throws(() => readConfig({ ...ENV, JOBS: '{"0 1 * * *": "x.sh"}' }), /JOBS/);
});

test("dispatch: request matches GitHub's workflow_dispatch API", async () => {
  const f = fakeFetch([204]);
  await dispatch("submit.yml", "0 1 * * *", readConfig(ENV), { fetchFn: f, delays: [], log: quiet });
  assert.equal(f.calls.length, 1);
  const { url, init } = f.calls[0];
  assert.equal(url, "https://api.github.com/repos/owner/job-repo/actions/workflows/submit.yml/dispatches");
  assert.equal(init.method, "POST");
  assert.equal(init.headers.Authorization, "Bearer test-token");
  assert.equal(init.headers.Accept, "application/vnd.github+json");
  assert.ok(init.headers["User-Agent"]);
  assert.deepEqual(JSON.parse(init.body), { ref: "main", inputs: { schedule: "0 1 * * *" } });
});

test("dispatch: 5xx and network errors retry, then succeed", async () => {
  const f = fakeFetch([502, new TypeError("boom"), 204]);
  await dispatch("collect.yml", "c", readConfig(ENV), { fetchFn: f, delays: [0, 0], log: quiet });
  assert.equal(f.calls.length, 3);
});

test("dispatch: 4xx fails at once; persistent 5xx fails after retries", async () => {
  const f404 = fakeFetch([404]);
  await assert.rejects(dispatch("x.yml", "c", readConfig(ENV), { fetchFn: f404, delays: [0, 0], log: quiet }), /HTTP 404/);
  assert.equal(f404.calls.length, 1);
  const f500 = fakeFetch([500]);
  await assert.rejects(dispatch("x.yml", "c", readConfig(ENV), { fetchFn: f500, delays: [0, 0], log: quiet }), /HTTP 500/);
  assert.equal(f500.calls.length, 3);
  // any other 2xx is accepted too (GitHub answers 204, or 200 with return_run_details)
  await dispatch("x.yml", "c", readConfig(ENV), { fetchFn: fakeFetch([200]), delays: [], log: quiet });
  await assert.rejects(dispatch("x.yml", "c", readConfig(ENV), { fetchFn: fakeFetch([302]), delays: [], log: quiet }), /HTTP 302/);
});

test("dispatch: each attempt has a timeout; a timed-out attempt is retried", async () => {
  let n = 0;
  const hangThenOk = async (url, init) => {
    assert.ok(init.signal instanceof AbortSignal);
    if (++n === 1) {
      // never answers: only the abort signal ends this attempt
      return new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason)));
    }
    return { status: 204 };
  };
  const lines = [];
  await dispatch("x.yml", "c", readConfig(ENV), { fetchFn: hangThenOk, delays: [0], timeoutMs: 20, log: (l) => lines.push(l) });
  assert.equal(n, 2);
  assert.match(lines[0], /network error \(TimeoutError\)/);
});

test("logs carry file names and status codes only, never the token or body", async () => {
  const lines = [];
  await dispatch("submit.yml", "0 1 * * *", readConfig(ENV), { fetchFn: fakeFetch([204]), delays: [], log: (l) => lines.push(l) });
  assert.deepEqual(lines, ["dispatch submit.yml: HTTP 204, attempt 1"]);
});

test("run: every mapped workflow is attempted, and one failure fails the run", async () => {
  const f = fakeFetch([403, 204]);
  await assert.rejects(run("0 5 * * *", ENV, { fetchFn: f, delays: [], log: quiet }), /HTTP 403/);
  assert.equal(f.calls.length, 2);
});

test("scheduled handler awaits every retry before returning, and records success", async () => {
  const f = fakeFetch([503, 204]);
  let p;
  await worker.scheduled({ cron: "0 1 * * *" }, ENV, { waitUntil: (x) => { p = x; } }, { fetchFn: f, delays: [0], log: quiet });
  assert.equal(f.calls.length, 2); // both attempts happened before scheduled() returned
  await p; // resolves: success
});

test("scheduled handler hands a rejecting promise to waitUntil on failure", async () => {
  let p;
  const origError = console.error;
  console.error = quiet;
  try {
    // returns normally (the failure is recorded through waitUntil, not thrown twice)
    await worker.scheduled({ cron: "0 9 * * *" }, ENV, { waitUntil: (x) => { p = x; } });
    await assert.rejects(p, DispatchError);
  } finally {
    console.error = origError;
  }
});
