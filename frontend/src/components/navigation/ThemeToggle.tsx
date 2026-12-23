import React from "react";
import { Moon, Sun } from "lucide-react";
import type { ThemeMode } from "../../hooks/useTheme";

interface ThemeToggleProps {
  theme: ThemeMode;
  onToggle: () => void;
}

export const ThemeToggle: React.FC<ThemeToggleProps> = ({ theme, onToggle }) => {
  const isDark = theme === "dark";
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
      aria-pressed={isDark}
      className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded border border-slate-200 dark:border-neutral-700 bg-white dark:bg-black hover:bg-slate-50 dark:hover:bg-neutral-900 text-xs font-medium text-slate-700 dark:text-white transition-colors"
    >
      {isDark ? <Sun className="w-3.5 h-3.5 text-amber-400" /> : <Moon className="w-3.5 h-3.5 text-slate-600" />}
      <span>{isDark ? "Light" : "Dark"}</span>
    </button>
  );
};
