// The only place that talks to the local server — every API call (reads AND mutations) carries the
// per-process session credential (the CSRF token), because the server requires it on all data APIs,
// not just state-changing ones (R-SEC-1: a data read returns CV PII and must be credentialed too).
//
// The token + the 403 interceptor are read/registered at CALL time, not at import — the same
// testability stance config.js documents — so a node runner can import this module and exercise the
// interceptor without a DOM.

function csrfToken() {
  const el = document.querySelector('meta[name="csrf-token"]');
  return el ? el.content : "";
}

// A 403 on ANY data API means THIS page's per-process CSRF token no longer matches the server's — i.e.
// the local server was restarted (F069). No retry can fix a stale token; only a page reload fetches a
// fresh one. Callers register ONE handler here so a single place — covering every POST and GET,
// including the batch poll — surfaces the honest "reload" guidance instead of a misleading "try again".
let _onForbidden = null;
export function onForbidden(handler) {
  _onForbidden = handler;
}

async function _send(url, opts) {
  const resp = await fetch(url, opts);
  if (resp.status === 403 && _onForbidden) _onForbidden();
  return resp;
}

export async function postJson(url, body) {
  const opts = { method: "POST", headers: { "X-CSRF-Token": csrfToken() } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  return _send(url, opts);
}

export async function getJson(url) {
  return _send(url, { headers: { "X-CSRF-Token": csrfToken() } });
}

// Cooperatively cancel a running batch (F013). Path/method live here (the transport layer) so the
// cancel-dispatch is node-testable and the Py↔JS contract test pins the POST + the /batch/…/cancel
// route. No body — the server route takes only the job id from the URL.
export function cancelBatch(jobId) {
  return postJson("/batch/" + jobId + "/cancel");
}
