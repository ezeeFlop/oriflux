import test from "node:test";
import assert from "node:assert/strict";
import { configuration } from "./index.mjs";
const key = "ofx_read_test";
test("only secure remote destinations and read credentials", () => {
  assert.equal(configuration({ OFX_API_KEY: key, OFX_BASE_URL: "https://analytics.example" }).url.href, "https://analytics.example/mcp");
  assert.equal(configuration({ OFX_API_KEY: key, OFX_BASE_URL: "http://localhost:8080" }).url.protocol, "http:");
  for (const base of ["http://remote.example", "https://user:pass@remote.example", "https://remote.example/?key=secret"]) {
    assert.throws(() => configuration({ OFX_API_KEY: key, OFX_BASE_URL: base }));
  }
  assert.throws(() => configuration({ OFX_API_KEY: "ofx_ing_public" }));
});
