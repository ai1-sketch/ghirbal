// The only place that talks to the local server — every API call (reads AND mutations) carries the
// per-process session credential (the CSRF token), because the server requires it on all data APIs,
// not just state-changing ones (R-SEC-1: a data read returns CV PII and must be credentialed too).

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;

export async function postJson(url, body) {
  const opts = { method: "POST", headers: { "X-CSRF-Token": CSRF_TOKEN } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  return fetch(url, opts);
}

export async function getJson(url) {
  return fetch(url, { headers: { "X-CSRF-Token": CSRF_TOKEN } });
}
