"use client";

import { useSyncExternalStore } from "react";

import { chooseTheme, currentTheme, DEFAULT_THEME, onThemeChange, THEMES } from "@/lib/theme";

/** Choose the app's colours. It changes at once and is kept in this browser. */
export default function ColorThemePicker() {
  const chosen = useSyncExternalStore(onThemeChange, currentTheme, () => DEFAULT_THEME);
  return (
    <fieldset className="mt-space-6 border-t border-black/5 pt-space-5 dark:border-white/10">
      <legend className="sr-only">Color theme</legend>
      <p aria-hidden className="mb-space-2 text-label font-bold uppercase tracking-wide text-text2 dark:text-text2-dark">
        Color theme
      </p>
      <div className="grid grid-cols-2 gap-space-2">
        {THEMES.map((theme) => (
          <label
            key={theme.id}
            className={`flex cursor-pointer items-center gap-space-2 rounded-sm border px-space-3 py-space-2 text-small text-text1 has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent-ink dark:text-text1-dark ${
              chosen === theme.id ? "border-accent-ink font-semibold" : "border-black/10 dark:border-white/10"
            }`}
          >
            <input
              type="radio"
              name="color-theme"
              value={theme.id}
              checked={chosen === theme.id}
              onChange={() => chooseTheme(theme.id)}
              className="accent-accent"
            />
            {/* Drawn in that theme's own colours. */}
            <span
              aria-hidden
              data-theme={theme.id}
              className="flex h-[20px] w-[32px] flex-shrink-0 overflow-hidden rounded-[6px] border border-black/15 dark:border-white/20"
            >
              <span className="flex-1 bg-bg dark:bg-bg-dark" />
              <span className="flex-1 bg-accent" />
            </span>
            {theme.name}
          </label>
        ))}
      </div>
      <p className="mt-space-2 text-label text-text2 dark:text-text2-dark">
        Kept in this browser. Light or dark follows your computer.
      </p>
    </fieldset>
  );
}
