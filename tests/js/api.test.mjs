// The transport layer: the CSRF header, the cancel dispatch (F013), and the 403 stale-session
// interceptor (F069). api.js reads document/fetch at CALL time (config.js's testability stance), so we
// stub the two browser globals and exercise it with no DOM.
import test from "node:test";
import assert from "node:assert/strict";

import {
  cancelBatch,
  getJson,
  onForbidden,
  postJson,
} from "../../src/ghirbal/adapters/inbound/http/static/js/api.js";

globalThis.document = { querySelector: () => ({ content: "tok-123" }) };

function stubFetch(response) {
  const calls = [];
  globalThis.fetch = async (url, opts) => {
    calls.push({ url, opts });
    return response;
  };
  return calls;
}

test("postJson sends POST + the CSRF header + a JSON body", async () => {
  const calls = stubFetch({ status: 200 });
  await postJson("/rubric", { a: 1 });
  assert.equal(calls[0].opts.method, "POST");
  assert.equal(calls[0].opts.headers["X-CSRF-Token"], "tok-123");
  assert.equal(calls[0].opts.body, JSON.stringify({ a: 1 }));
});

test("getJson defaults to GET and still carries the CSRF header (a data read returns PII)", async () => {
  const calls = stubFetch({ status: 200 });
  await getJson("/batch/x");
  assert.equal(calls[0].opts.method, undefined); // no method option -> fetch defaults to GET
  assert.equal(calls[0].opts.headers["X-CSRF-Token"], "tok-123");
});

test("cancelBatch POSTs the /batch/{id}/cancel route (F013 cancel dispatch)", async () => {
  const calls = stubFetch({ status: 200 });
  await cancelBatch("job-9");
  assert.equal(calls[0].url, "/batch/job-9/cancel");
  assert.equal(calls[0].opts.method, "POST");
});

test("any 403 fires the onForbidden interceptor ONCE — the single stale-session detection (F069)", async () => {
  stubFetch({ status: 403 });
  let hits = 0;
  onForbidden(() => (hits += 1));
  await postJson("/rubric/x/approve");
  assert.equal(hits, 1);
});

test("a non-403 response does NOT fire the interceptor (only a stale token triggers the reload banner)", async () => {
  stubFetch({ status: 500 });
  let hits = 0;
  onForbidden(() => (hits += 1));
  await getJson("/batch/x");
  assert.equal(hits, 0);
});
