import { lazy, Suspense, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, Route, Routes, useLocation, useParams } from "react-router-dom";
import Shell from "./components/Shell";
import { auth } from "./lib/api";
import { PROJECT_SECTIONS, type SectionKey } from "./lib/sections";
import { DashboardProvider } from "./lib/state";
const ApiView = lazy(() => import("./views/ApiView"));
const AlertsView = lazy(() => import("./views/AlertsView"));
const AnnotationsView = lazy(() => import("./views/AnnotationsView"));
const DocsView = lazy(() => import("./views/DocsView"));
const GlossaryView = lazy(() => import("./views/GlossaryView"));
const GoalsView = lazy(() => import("./views/GoalsView"));
const HomeView = lazy(() => import("./views/HomeView"));
const LiveView = lazy(() => import("./views/LiveView"));
const ProductView = lazy(() => import("./views/ProductView"));
const ProjectSettingsView = lazy(() => import("./views/ProjectSettingsView"));
const Login = lazy(() => import("./views/Login"));
const OrgSettingsView = lazy(() => import("./views/OrgSettingsView"));
const OverviewView = lazy(() => import("./views/OverviewView"));
const PublicView = lazy(() => import("./views/PublicView"));
const WelcomeView = lazy(() => import("./views/WelcomeView"));
const WebView = lazy(() => import("./views/WebView"));

function RouteContent({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  return <Suspense fallback={<p role="status" className="p-6">{t("common.loading")}</p>}>{children}</Suspense>;
}

/** Every section of the target IA has shipped — one view per route. */
const SECTION_VIEWS: Partial<Record<SectionKey, JSX.Element>> = {
  overview: <RouteContent><OverviewView /></RouteContent>,
  web: <RouteContent><WebView /></RouteContent>,
  api: <RouteContent><ApiView /></RouteContent>,
  product: <RouteContent><ProductView /></RouteContent>,
  goals: <RouteContent><GoalsView /></RouteContent>,
  alerts: <RouteContent><AlertsView /></RouteContent>,
  live: <RouteContent><LiveView /></RouteContent>,
  annotations: <RouteContent><AnnotationsView /></RouteContent>,
  projectSettings: <RouteContent><ProjectSettingsView /></RouteContent>,
};

function RequireAuth({ children }: { children: JSX.Element }) {
  if (!auth.token) return <Navigate to="/login" replace />;
  return children;
}

/** /p/:id lands on the overview cockpit (issue #68). */
function ProjectIndexRedirect() {
  const { projectId } = useParams();
  const { search } = useLocation();
  return <Navigate to={`/p/${projectId}/overview${search}`} replace />;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<RouteContent><Login /></RouteContent>} />
      <Route
        path="/welcome"
        element={
          <RequireAuth>
            <RouteContent><WelcomeView /></RouteContent>
          </RequireAuth>
        }
      />
      <Route path="/public/:token" element={<RouteContent><PublicView /></RouteContent>} />
      <Route
        element={
          <RequireAuth>
            <DashboardProvider>
              <Shell />
            </DashboardProvider>
          </RequireAuth>
        }
      >
        <Route path="/" element={<RouteContent><HomeView /></RouteContent>} />
        <Route path="/glossary" element={<RouteContent><GlossaryView /></RouteContent>} />
        <Route path="/docs" element={<RouteContent><DocsView /></RouteContent>} />
        <Route path="/docs/:slug" element={<RouteContent><DocsView /></RouteContent>} />
        <Route path="/settings/org" element={<RouteContent><OrgSettingsView /></RouteContent>} />
        <Route path="/p/:projectId" element={<ProjectIndexRedirect />} />
        {PROJECT_SECTIONS.map(({ key, path }) => (
          <Route
            key={key}
            path={`/p/:projectId/${path}`}
            element={SECTION_VIEWS[key]}
          />
        ))}
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
