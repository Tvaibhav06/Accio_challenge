import React, { useCallback, useEffect, useState } from "react";
import { AppShell, AppRoute } from "./components/navigation/AppShell";
import { useOpsEvents } from "./hooks/useOpsEvents";
import { useTheme } from "./hooks/useTheme";
import { Login } from "./pages/Login";
import { Metrics } from "./pages/Metrics";
import { Operations } from "./pages/Operations";
import { Simulator } from "./pages/Simulator";
import { SystemHealth } from "./pages/SystemHealth";
import { authApi } from "./services/api";
import type { AuthUser } from "./types";

function defaultRouteForRole(role: AuthUser["role"]): AppRoute {
  if (role === "ops_head") return "metrics";
  if (role === "admin") return "health";
  return "operations";
}

export const App: React.FC = () => {
  const { theme, toggleTheme } = useTheme();
  const [user, setUser] = useState<AuthUser | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [route, setRoute] = useState<AppRoute>("operations");
  const [simulatorAwb, setSimulatorAwb] = useState<string | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);

  useEffect(() => {
    let active = true;
    authApi
      .me()
      .then((u) => {
        if (!active) return;
        setUser(u);
        setRoute(defaultRouteForRole(u.role));
      })
      .catch(() => {
        if (active) setUser(null);
      })
      .finally(() => {
        if (active) setCheckingSession(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const handleSseEvent = useCallback(() => {
    setRefreshSignal((n) => n + 1);
  }, []);

  const { sseConnected } = useOpsEvents(Boolean(user), handleSseEvent);

  const handleLoginSuccess = (u: AuthUser) => {
    setUser(u);
    setRoute(defaultRouteForRole(u.role));
  };

  const handleLogout = async () => {
    await authApi.logout().catch(() => undefined);
    setUser(null);
    setSimulatorAwb(null);
  };

  if (checkingSession) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-black text-xs text-slate-500 dark:text-neutral-300">
        Verifying session...
      </div>
    );
  }

  if (!user) {
    return <Login theme={theme} onToggleTheme={toggleTheme} onSuccess={handleLoginSuccess} />;
  }

  return (
    <AppShell
      user={user}
      activeRoute={route}
      onNavigate={setRoute}
      sseConnected={sseConnected}
      theme={theme}
      onToggleTheme={toggleTheme}
      onLogout={handleLogout}
    >
      {route === "operations" && (
        <Operations
          user={user}
          refreshSignal={refreshSignal}
          onOpenSimulator={(awb) => {
            setSimulatorAwb(awb);
            setRoute("simulator");
          }}
        />
      )}
      {route === "simulator" && (
        <Simulator initialAwb={simulatorAwb} refreshSignal={refreshSignal} />
      )}
      {route === "metrics" && <Metrics refreshSignal={refreshSignal} />}
      {route === "health" && <SystemHealth user={user} />}
    </AppShell>
  );
};

export default App;
