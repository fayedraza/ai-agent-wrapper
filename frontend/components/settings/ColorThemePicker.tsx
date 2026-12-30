"use client";

import { useSyncExternalStore, type ReactNode } from "react";

import { chooseMode, chooseTheme, currentMode, currentTheme, MODES, onColorsChange, THEMES } from "@/lib/theme";

function Choice({ group, id, chosen, onChoose, children }: {
  group: string;
  id: string;
  chosen: boolean;
  onChoose: () => void;
  children: ReactNode;
}) {
  return (
    <label
      className={`flex cursor-pointer items-center gap-space-2 rounded-sm border px-space-3 py-space-2 text-small text-text1 has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent-edge dark:text-text1-dark ${
        chosen ? "border-accent-edge font-semibold" : "border-black/10 dark:border-white/10"
      }`}
    >
      <input type="radio" name={group} value={id} checked={chosen} onChange={onChoose} className="accent-accent" />
      {children}
    </label>
  );
}

const HEADING = "mb-space-2 text-label font-bold uppercase tracking-wide text-text2 dark:text-text2-dark";

/** Choose the app's colours, and light or dark. Both change at once. */
export default function ColorThemePicker() {
  const theme = useSyncExternalStore(onColorsChange, currentTheme, () => THEMES[0].id);
  const mode = useSyncExternalStore(onColorsChange, currentMode, () => MODES[0].id);
  return (
    <div className="mt-space-6 border-t border-black/5 pt-space-5 dark:border-white/10">
      <fieldset>
        <legend className={HEADING}>Color theme</legend>
        <div className="grid grid-cols-2 gap-space-2">
          {THEMES.map(({ id, name }) => (
            <Choice key={id} group="color-theme" id={id} chosen={theme === id} onChoose={() => chooseTheme(id)}>
              {/* Drawn in that theme's own colours. */}
              <span
                aria-hidden
                data-theme={id}
                className="flex h-[20px] w-[32px] flex-shrink-0 overflow-hidden rounded-[6px] border border-black/15 dark:border-white/20"
              >
                <span className="flex-1 bg-bg dark:bg-bg-dark" />
                <span className="flex-1 bg-accent" />
              </span>
              {name}
            </Choice>
          ))}
        </div>
      </fieldset>
      <fieldset className="mt-space-4">
        <legend className={HEADING}>Light or dark</legend>
        <div className="flex flex-wrap gap-space-2">
          {MODES.map(({ id, name }) => (
            <Choice key={id} group="color-mode" id={id} chosen={mode === id} onChoose={() => chooseMode(id)}>
              {name}
            </Choice>
          ))}
        </div>
      </fieldset>
      <p className="mt-space-2 text-label text-text2 dark:text-text2-dark">Kept in this browser.</p>
    </div>
  );
}
