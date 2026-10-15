/** Real stdio bridge round trip; invoked by the isolated integration fixture. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
const client = new Client({ name: "oriflux-integration", version: "1" });
const transport = new StdioClientTransport({
  command: process.execPath, args: [new URL("index.mjs", import.meta.url).pathname],
  env: { ...process.env }, stderr: "pipe",
});
try {
  await client.connect(transport);
  const { tools } = await client.listTools();
  const manifest = JSON.parse(readFileSync(new URL("manifest.json", import.meta.url), "utf8"));
  assert.deepEqual(tools.map(t => t.name).sort(), manifest.tools.map(t => t.name).sort());
  assert.ok(tools.every(t => t.annotations.readOnlyHint));
  const context = await client.callTool({ name: "get_context", arguments: {} });
  assert.ok(!context.isError);
  assert.ok(JSON.stringify(context).includes(process.env.OFX_EXPECT_ORG));
  const projects = await client.callTool({ name: "list_projects", arguments: {} });
  assert.ok(!projects.isError);
  const blocked = await client.callTool({ name: "annotate", arguments: {} }).catch(() => ({ isError: true }));
  assert.equal(blocked.isError, true);
  process.stdout.write("stdio bridge protocol verified\n");
} finally { await client.close(); }
