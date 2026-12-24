import React, { useEffect, useState } from "react";
import { AlertCircle, Lock, Shield, UserCheck } from "lucide-react";
import { ThemeToggle } from "../components/navigation/ThemeToggle";
import type { ThemeMode } from "../hooks/useTheme";
import { ApiError, authApi } from "../services/api";
import type { AuthUser } from "../types";

interface LoginProps {
  theme: ThemeMode;
  onToggleTheme: () => void;
  onSuccess: (user: AuthUser) => void;
}

const BUILD_DEMO_FLAG = import.meta.env.VITE_DEMO_AUTH_ENABLED !== "false";

export const Login: React.FC<LoginProps> = ({ theme, onToggleTheme, onSuccess }) => {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [demoEnabled, setDemoEnabled] = useState<boolean>(BUILD_DEMO_FLAG);

  useEffect(() => {
    let active = true;
    authApi
      .config()
      .then((cfg) => {
        if (active && typeof cfg?.demo_auth_enabled === "boolean") {
          setDemoEnabled(cfg.demo_auth_enabled);
        }
      })
      .catch(() => {
        // Keep build-time fallback if /api/auth/config is unavailable
      });
    return () => {
      active = false;
    };
  }, []);

  const handlePasswordLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const user = await authApi.loginPassword(email, password);
      onSuccess(user);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Unable to sign in");
    } finally {
      setLoading(false);
    }
  };

  const handleDemoLogin = async (role: "ops_head" | "ndr_agent" | "admin") => {
    setError(null);
    setLoading(true);
    try {
      const user = await authApi.loginDemo(role);
      onSuccess(user);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Demo login unavailable");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 dark:bg-black flex flex-col justify-center py-12 px-4 sm:px-6 lg:px-8 relative">
      <div className="fixed top-4 right-4 z-20">
        <ThemeToggle theme={theme} onToggle={onToggleTheme} />
      </div>

      <div className="sm:mx-auto sm:w-full sm:max-w-md">
        <div className="flex items-center justify-center gap-2.5">
          <div className="w-9 h-9 rounded bg-slate-900 dark:bg-white text-white dark:text-black flex items-center justify-center font-semibold text-sm">
            DN
          </div>
          <div>
            <h1 className="text-lg font-semibold text-slate-900 dark:text-white tracking-tight">
              Dellivery NDR Rescue
            </h1>
            <p className="text-xs text-slate-500 dark:text-neutral-400">Last-Mile Operations Workbench</p>
          </div>
        </div>
      </div>

      <div className="mt-6 sm:mx-auto sm:w-full sm:max-w-md">
        <div className="bg-white dark:bg-[#0a0a0a] border border-slate-200 dark:border-neutral-800 rounded-md px-6 py-7 shadow-sm">
          {error && (
            <div
              role="alert"
              className="mb-4 flex items-start gap-2 rounded border border-rose-200 dark:border-rose-700 bg-rose-50 dark:bg-rose-950 px-3 py-2.5 text-xs text-rose-800 dark:text-rose-200"
            >
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <form onSubmit={handlePasswordLogin} className="space-y-4">
            <div>
              <label htmlFor="email" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                Work Email
              </label>
              <input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@dellivery.example"
                className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-3 py-2 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 dark:placeholder:text-neutral-500 focus:outline-none focus:ring-2 focus:ring-slate-900 dark:focus:ring-white"
              />
            </div>

            <div>
              <label htmlFor="password" className="block text-xs font-medium text-slate-700 dark:text-neutral-200 mb-1">
                Password
              </label>
              <input
                id="password"
                type="password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded border border-slate-300 dark:border-neutral-700 bg-white dark:bg-black px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-slate-900 dark:focus:ring-white"
              />
            </div>

            <button
              type="submit"
              disabled={loading}
              className="w-full inline-flex items-center justify-center gap-2 rounded bg-slate-900 dark:bg-white px-4 py-2 text-sm font-medium text-white dark:text-black hover:bg-slate-800 dark:hover:bg-neutral-200 disabled:opacity-50"
            >
              <Lock className="w-4 h-4" />
              {loading ? "Signing in..." : "Sign in"}
            </button>
          </form>

          {demoEnabled && (
            <div className="mt-6 pt-5 border-t border-slate-200 dark:border-neutral-800">
              <div className="flex items-center justify-between mb-3">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-neutral-400">
                  Demo Role Switcher
                </span>
                <span className="text-[11px] text-slate-400 dark:text-neutral-500">DEMO_AUTH_ENABLED</span>
              </div>
              <div className="grid grid-cols-1 gap-2">
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => handleDemoLogin("ndr_agent")}
                  className="flex items-center justify-between rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] hover:bg-slate-100 dark:hover:bg-neutral-900 px-3 py-2 text-left transition-colors"
                >
                  <div>
                    <div className="text-xs font-semibold text-slate-900 dark:text-white">NDR Desk Agent</div>
                    <div className="text-[11px] text-slate-500 dark:text-neutral-400">
                      Live Queue, Human Takeover, Manual Actions, Simulator
                    </div>
                  </div>
                  <UserCheck className="w-4 h-4 text-slate-500 dark:text-neutral-300" />
                </button>

                <button
                  type="button"
                  disabled={loading}
                  onClick={() => handleDemoLogin("ops_head")}
                  className="flex items-center justify-between rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] hover:bg-slate-100 dark:hover:bg-neutral-900 px-3 py-2 text-left transition-colors"
                >
                  <div>
                    <div className="text-xs font-semibold text-slate-900 dark:text-white">Operations Head</div>
                    <div className="text-[11px] text-slate-500 dark:text-neutral-400">
                      Metrics & Cost, Brand Analytics, Full Desk Oversight
                    </div>
                  </div>
                  <Shield className="w-4 h-4 text-slate-500 dark:text-neutral-300" />
                </button>

                <button
                  type="button"
                  disabled={loading}
                  onClick={() => handleDemoLogin("admin")}
                  className="flex items-center justify-between rounded border border-slate-200 dark:border-neutral-800 bg-slate-50 dark:bg-[#111111] hover:bg-slate-100 dark:hover:bg-neutral-900 px-3 py-2 text-left transition-colors"
                >
                  <div>
                    <div className="text-xs font-semibold text-slate-900 dark:text-white">System Administrator</div>
                    <div className="text-[11px] text-slate-500 dark:text-neutral-400">
                      TMS Health, Rate Limits, Webhooks, Poll & Audit Export
                    </div>
                  </div>
                  <Lock className="w-4 h-4 text-slate-500 dark:text-neutral-300" />
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
