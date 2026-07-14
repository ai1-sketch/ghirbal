// The only place that talks to the local server for mutations — carries the per-process CSRF token.

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;

export async function postJson(url, body) {
  const opts = { method: "POST", headers: { "X-CSRF-Token": CSRF_TOKEN } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  return fetch(url, opts);
}
