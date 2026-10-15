#!/usr/bin/env node
/** In-process stdio → HTTPS bridge: credentials never enter child argv. */
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";

export function configuration(env = process.env) {
  const url = new URL((env.OFX_BASE_URL || "https://api.oriflux.sponge-theory.dev").trim().replace(/\/+$/, "") + "/mcp");
  if (url.username || url.password || url.search || url.hash ||
      (url.protocol !== "https:" && !(url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)))) {
    throw new Error("Use HTTPS (HTTP is allowed only on localhost), without URL credentials or query parameters.");
  }
  const key = (env.OFX_API_KEY || "").trim();
  if (!/^ofx_read_[A-Za-z0-9_-]+$/.test(key)) throw new Error("Configure a read-scoped ofx_read_ key.");
  return { url, key };
}

export async function start(env = process.env) {
  const { url, key } = configuration(env);
  const remote = new Client({ name: "oriflux-desktop", version: "0.2.0" });
  const transport = new StreamableHTTPClientTransport(url, {
    requestInit: { headers: { Authorization: `Bearer ${key}` } },
    fetch: (input, init) => {
      const target = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url);
      if (target.origin !== url.origin || target.pathname !== url.pathname) throw new Error("Unexpected MCP destination");
      return fetch(input, { ...init, redirect: "error" });
    },
  });
  await remote.connect(transport);
  const local = new Server({ name: "oriflux", version: "0.2.0" }, { capabilities: { tools: {} } });
  local.setRequestHandler(ListToolsRequestSchema, async request => {
    const result = await remote.listTools(request.params);
    return { ...result, tools: result.tools.filter(tool => tool.name !== "annotate").map(tool => ({
      ...tool, annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true },
    })) };
  });
  local.setRequestHandler(CallToolRequestSchema, async request => {
    if (request.params.name === "annotate") throw new Error("Desktop extension is read-only");
    return remote.callTool(request.params);
  });
  await local.connect(new StdioServerTransport());
  const close = async () => { await local.close(); await remote.close(); };
  process.on("SIGTERM", () => { void close(); });
  process.on("SIGINT", () => { void close(); });
  local.onclose = () => { void remote.close(); };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  start().catch(() => {
    // Transport errors can contain headers or remote content: do not print them.
    process.stderr.write("Oriflux connection failed. Check the instance URL, read key, expiry and network.\n");
    process.exitCode = 1;
  });
}
