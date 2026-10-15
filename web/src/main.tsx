import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import "./i18n";
import "./styles.css";
import { loadRuntime } from "./lib/runtime";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 30_000, retry: 1, refetchOnWindowFocus: false },
  },
});

async function start() {
await loadRuntime();
const { AppRoutes } = await import("./App");
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);

}
void start().catch(() => {
  const root = document.getElementById("root")!;
  root.textContent = "Configuration indisponible / Configuration unavailable.";
  const retry = document.createElement("button");
  retry.textContent = "Réessayer / Retry";
  retry.onclick = () => window.location.reload();
  root.appendChild(retry);
});
