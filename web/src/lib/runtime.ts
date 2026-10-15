export const runtime = { google_client_id: "", ingest_path: "/ingest", mcp_path: "/mcp" };
export async function loadRuntime(): Promise<void> {
  const response = await fetch("/api/v1/config");
  if (!response.ok) throw new Error("Configuration unavailable");
  Object.assign(runtime, await response.json());
  const previous = localStorage.getItem("oriflux.token");
  if (previous && previous !== "cookie") localStorage.removeItem("oriflux.token");
}
