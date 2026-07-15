// The base64 encoder round-trips arbitrary bytes, including across the 0x8000 chunk boundary (ADR-0019).
import test from "node:test";
import assert from "node:assert/strict";

import { bytesToB64 } from "../../src/ghirbal/adapters/inbound/http/static/js/b64.js";

test("bytesToB64 round-trips arbitrary bytes (incl. 0x00 and 0xFF)", () => {
  const bytes = new Uint8Array([0, 1, 2, 65, 66, 254, 255]);
  assert.deepEqual([...Buffer.from(bytesToB64(bytes), "base64")], [...bytes]);
});

test("bytesToB64 handles a buffer larger than the 0x8000 chunk (>64 KB)", () => {
  const bytes = new Uint8Array(70_000);
  for (let i = 0; i < bytes.length; i++) bytes[i] = i % 256;
  const back = Buffer.from(bytesToB64(bytes), "base64");
  assert.equal(back.length, bytes.length);
  assert.deepEqual([...back], [...bytes]);
});

test("bytesToB64 of empty bytes is the empty string", () => {
  assert.equal(bytesToB64(new Uint8Array(0)), "");
});
