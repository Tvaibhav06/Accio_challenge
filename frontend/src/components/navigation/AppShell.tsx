import React from "react";
import {
  Activity,
  BarChart3,
  Inbox,
  LogOut,
  MessageSquare,
  Radio,
  ShieldCheck,
  WifiOff,
} from "lucide-react";
import type { ThemeMode } from "../../hooks/useTheme";
import type { AuthUser } from "../../types";
import { ThemeToggle } from "./ThemeToggle";

export type AppRoute = "operations" | "simulator" | "metrics" | "health";

interface AppShellProps {
  user: AuthUser;
  activeRoute: AppRoute;
  onNavigate: (route: AppRoute) => void;
  sseConnected: boolean;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onLogout: () => void;
  children: React.ReactNode;
}

const ROLE_LABELS: Record<AuthUser["role"], string> = {
  ops_head: "Operations Head",
  ndr_agent: "NDR Desk Agent",
  admin: "Administrator",
};

export const AppShell: React.FC<AppShellProps> = ({
  user,
  activeRoute,
  onNavigate,
  sseConnected,
  theme,
  onToggleTheme,
  onLogout,
  children,
}) => {
  const navItems: Array<{ id: AppRoute; label: string; icon: React.ReactNode; allowed: boolean }> = [
    {
      id: "operations",
      label: "Live Queue",
      icon: <Inbox className="w-4 h-4" />,
      allowed: true,
    },
    {
      id: "simulator",
      label: "Customer Simulator",
      icon: <MessageSquare className="w-4 h-4" />,
      allowed: true,
    },
    {
      id: "metrics",
      label: "Metrics & Cost",
      icon: <BarChart3 className="w-4 h-4" />,
      allowed: user.role === "ops_head" || user.role === "admin",
    },
    {
      id: "health",
      label: "System & Audit",
      icon: <Activity className="w-4 h-4" />,
      allowed: user.role === "admin" || user.role === "ops_head",
    },
  ];

  return (
    <div className="min-h-screen flex flex-col bg-slate-50 text-slate-900 dark:bg-black dark:text-white">
      <header className="sticky top-0 z-30 h-14 bg-white dark:bg-[#0a0a0a] border-b border-slate-200 dark:border-neutral-800 px-4 lg:px-6 flex items-center justify-between gap-4">
        <div className="flex items-center gap-6">
          <div className="flex items-center gap-2.5">
            <div className="w-7 h-7 rounded bg-slate-900 dark:bg-white text-white dark:text-black flex items-center justify-center font-semibold text-xs tracking-tight">
              DN
            </div>
            <div>
              <span className="font-semibold text-sm tracking-tight text-slate-900 dark:text-white">
                Dellivery NDR Rescue
              </span>
              <span className="hidden sm:inline-block ml-2 text-[11px] font-medium text-slate-500 dark:text-neutral-300 border border-slate-200 dark:border-neutral-700 rounded px-1.5 py-0.5">
                Pilot Ops
              </span>
            </div>
          </div>

          <nav aria-label="Primary" className="hidden md:flex items-center gap-1">
            {navItems
              .filter((item) => item.allowed)
              .map((item) => {
                const active = activeRoute === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => onNavigate(item.id)}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-medium transition-colors ${
                      active
                        ? "bg-slate-900 text-white dark:bg-white dark:text-black"
                        : "text-slate-600 dark:text-neutral-300 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-neutral-900"
                    }`}
                  >
                    {item.icon}
                    {item.label}
                  </button>
                );
              })}
          </nav>
        </div>

        <div className="flex items-center gap-2.5">
          <div
            title={sseConnected ? "Connected to /api/sse/ops" : "SSE disconnected — 4s polling active"}
            className={`hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1 rounded border text-[11px] font-medium ${
              sseConnected
                ? "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-700"
                : "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-700"
            }`}
          >
            {sseConnected ? <Radio className="w-3 h-3" /> : <WifiOff className="w-3 h-3" />}
            <span>{sseConnected ? "Live SSE" : "4s Polling Fallback"}</span>
          </div>

          <ThemeToggle theme={theme} onToggle={onToggleTheme} />

          <div className="hidden lg:flex items-center gap-2 border-l border-slate-200 dark:border-neutral-800 pl-3">
            <ShieldCheck className="w-4 h-4 text-slate-400 dark:text-neutral-400" />
            <div className="text-right leading-tight">
              <div className="text-xs font-medium text-slate-900 dark:text-white">{user.name}</div>
              <div className="text-[11px] text-slate-500 dark:text-neutral-400">{ROLE_LABELS[user.role]}</div>
            </div>
          </div>

          <button
            type="button"
            onClick={onLogout}
            aria-label="Sign out"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-black hover:bg-slate-50 dark:hover:bg-neutral-900 text-xs font-medium text-slate-700 dark:text-white"
          >
            <LogOut className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Sign out</span>
          </button>
        </div>
      </header>

      {/* Mobile navigation bar */}
      <nav aria-label="Mobile Navigation" className="md:hidden flex items-center gap-1 overflow-x-auto bg-white dark:bg-[#0a0a0a] border-b border-slate-200 dark:border-neutral-800 px-3 py-2">
        {navItems
          .filter((item) => item.allowed)
          .map((item) => {
            const active = activeRoute === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onNavigate(item.id)}
                className={`inline-flex shrink-0 items-center gap-1.5 px-2.5 py-1.5 rounded text-xs font-medium ${
                  active
                    ? "bg-slate-900 text-white dark:bg-white dark:text-black"
                    : "text-slate-600 dark:text-neutral-300 bg-slate-100 dark:bg-neutral-900 border border-transparent dark:border-neutral-800"
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            );
          })}
      </nav>

      <main className="flex-1 flex flex-col min-h-0">{children}</main>
    </div>
  );
};
