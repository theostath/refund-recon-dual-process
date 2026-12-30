// Requests to the console's own API.

export class ApiError extends Error {
  constructor(code, message, state = null) {
    super(message);
    this.code = code;
    this.state = state;
  }
}

/**
 * One request. `person` says that somebody clicked or typed: only then does a GET count as
 * activity, so that polling never keeps a forgotten session alive.
 */
export async function api(path, { body, person = false } = {}) {
  const headers = {};
  const options = { headers, credentials: "same-origin", cache: "no-store" };
  if (body !== undefined) {
    options.method = "POST";
    options.body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  } else if (person) {
    headers["X-Recon-Action"] = "1";
  }
  let answer;
  try {
    answer = await fetch(path, options);
  } catch {
    throw new ApiError("offline", "The console does not answer. Is it still running?");
  }
  const content = await answer.json().catch(() => null);
  if (answer.ok && content !== null) return content;
  const error = content?.error;
  throw new ApiError(
    error?.code ?? "internal",
    error?.message ?? "The console gave an answer that this page cannot read.",
    error?.state ?? null,
  );
}

const part = encodeURIComponent;

export const paths = {
  signIn: "/api/sign-in",
  signOut: "/api/sign-out",
  me: "/api/me",
  options: "/api/options",
  summary: "/api/summary",
  runs: "/api/runs",
  cases: "/api/cases",
  books: "/api/books",
  crashPoints: "/api/crash-points",
  kill: "/api/worker/kill",
  restart: "/api/worker/restart",
  casesOf: (run) => `/api/cases?run=${part(run)}`,
  waiting: "/api/cases?waiting=true",
  oneCase: (run, id) => `/api/runs/${part(run)}/cases/${part(id)}`,
  questions: (run, id) => `/api/runs/${part(run)}/cases/${part(id)}/questions`,
  cancel: (run, id) => `/api/runs/${part(run)}/cases/${part(id)}/cancel`,
  decision: (item) => `/api/reviews/${part(item)}/decision`,
  audit: (limit, before) => `/api/audit?limit=${limit}${before ? `&before=${before}` : ""}`,
};
