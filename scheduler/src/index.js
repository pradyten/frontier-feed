// Nightly scheduler: a Cloudflare Worker whose Cron Triggers start the private job repo's
// workflows through GitHub's workflow_dispatch API (DECISIONS 2026-12-16; GitHub's own cron started
// runs 11-16 hours late and dropped most collect runs, #55).
//
// Nothing about the schedule lives in this file. Configuration (all private, set by the owner):
//   GH_TOKEN  secret: fine-grained token, one repository, "Actions: read and write" only
//   GH_REPO   var:    "owner/name" of the private job repo
//   GH_REF    var:    branch the workflows run from (default "main")
//   JOBS      var:    JSON object {"<cron expression>": "<workflow file>" or ["a.yml", "b.yml"]}
// Every cron in the Worker's Cron Triggers must appear in JOBS with exactly the same spelling.
//
// Logs carry workflow file names and HTTP status codes only.

const API = "https://api.github.com";
const RETRY_DELAYS_MS = [5_000, 30_000]; // 3 attempts; only network errors, timeouts and 5xx/429 retry
const TIMEOUT_MS = 20_000; // per attempt; a timed-out attempt counts as a network error

export class DispatchError extends Error {}

/** Parse and check the Worker's configuration. Throws DispatchError on anything missing or malformed. */
export function readConfig(env) {
  if (!env.GH_TOKEN) throw new DispatchError("GH_TOKEN secret is not set");
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(env.GH_REPO || "")) {
    throw new DispatchError("GH_REPO must be set as owner/name");
  }
  let jobs = env.JOBS;
  if (typeof jobs === "string") {
    try {
      jobs = JSON.parse(jobs);
    } catch {
      throw new DispatchError("JOBS is not valid JSON");
    }
  }
  if (!jobs || typeof jobs !== "object" || Array.isArray(jobs)) {
    throw new DispatchError("JOBS must be a JSON object of cron -> workflow file(s)");
  }
  const table = {};
  for (const [cron, files] of Object.entries(jobs)) {
    const list = Array.isArray(files) ? files : [files];
    if (!list.length || !list.every((f) => typeof f === "string" && /^[A-Za-z0-9_.-]+\.ya?ml$/.test(f))) {
      throw new DispatchError("JOBS values must be workflow file names ending in .yml or .yaml");
    }
    table[cron] = list;
  }
  return { token: env.GH_TOKEN, repo: env.GH_REPO, ref: env.GH_REF || "main", jobs: table };
}

/** Workflow files for the cron that fired. Throws when the cron has no entry (a config mismatch). */
export function workflowsFor(cron, cfg) {
  const files = cfg.jobs[cron];
  if (!files) throw new DispatchError("the cron that fired has no entry in JOBS (check spelling and spacing)");
  return files;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** POST one workflow_dispatch. Resolves on any 2xx (GitHub answers 204); throws DispatchError otherwise (after retries). */
export async function dispatch(
  file, cron, cfg,
  { fetchFn = fetch, delays = RETRY_DELAYS_MS, timeoutMs = TIMEOUT_MS, log = console.log } = {},
) {
  const url = `${API}/repos/${cfg.repo}/actions/workflows/${encodeURIComponent(file)}/dispatches`;
  const init = {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${cfg.token}`,
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "frontier-feed-scheduler", // GitHub rejects requests without one
      "Content-Type": "application/json",
    },
    // `schedule` lets the run measure how late it started (FF_SCHEDULE), as github.event.schedule did.
    body: JSON.stringify({ ref: cfg.ref, inputs: { schedule: cron } }),
  };
  let last = "no attempt";
  for (let attempt = 0; attempt <= delays.length; attempt++) {
    if (attempt > 0) await sleep(delays[attempt - 1]);
    let status;
    // AbortController + setTimeout: both documented Workers APIs (Web standards page).
    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(Object.assign(new Error("timed out"), { name: "TimeoutError" })), timeoutMs);
    try {
      const res = await fetchFn(url, { ...init, signal: ac.signal });
      status = res.status;
    } catch (e) {
      last = `network error (${e?.name || "Error"})`;
      log(`dispatch ${file}: ${last}, attempt ${attempt + 1}`);
      continue;
    } finally {
      clearTimeout(timer);
    }
    log(`dispatch ${file}: HTTP ${status}, attempt ${attempt + 1}`);
    if (status >= 200 && status < 300) return;
    last = `HTTP ${status}`;
    if (status < 500 && status !== 429) break; // 401/403/404/422: retrying won't help
  }
  throw new DispatchError(`dispatch ${file} failed: ${last}`);
}

/** Dispatch every workflow mapped to `cron`. All are attempted; throws if any failed. */
export async function run(cron, env, opts = {}) {
  const cfg = readConfig(env);
  const results = await Promise.allSettled(workflowsFor(cron, cfg).map((f) => dispatch(f, cron, cfg, opts)));
  const failed = results.filter((r) => r.status === "rejected");
  if (failed.length) throw new DispatchError(failed.map((r) => r.reason.message).join("; "));
}

export default {
  // A rejected waitUntil promise marks the invocation as failed in the Worker's Cron Events.
  // The handler also awaits the work, so the invocation stays alive through every retry.
  async scheduled(controller, env, ctx, opts = {}) {
    const p = run(controller.cron, env, opts).catch((e) => {
      console.error(`scheduler failed: ${e.message}`);
      throw e;
    });
    ctx.waitUntil(p);
    await p.catch(() => {});
  },
};
