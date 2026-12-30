/** The colour theme: chosen in Settings, kept in this browser, and set as
 * `data-theme` on <html> (colours in `app/themes.css`). */

export const THEMES = [
  { id: "gold", name: "White and gold" },
  { id: "green", name: "Green" },
  { id: "blue", name: "Blue" },
  { id: "purple", name: "Purple" },
] as const;

export type ThemeId = (typeof THEMES)[number]["id"];

export const DEFAULT_THEME: ThemeId = "gold";

const KEY = "claude-wrapper-theme";

function known(value: string | null | undefined): ThemeId {
  return THEMES.find((theme) => theme.id === value)?.id ?? DEFAULT_THEME;
}

/** Runs before the page is drawn, so it never shows another theme first. */
export const THEME_SCRIPT = `try{var t=localStorage.getItem(${JSON.stringify(KEY)});if(${JSON.stringify(
  THEMES.map((theme) => theme.id)
)}.indexOf(t)>=0)document.documentElement.dataset.theme=t}catch(e){}`;

const listeners = new Set<() => void>();

export function currentTheme(): ThemeId {
  return known(document.documentElement.dataset.theme);
}

export function chooseTheme(id: ThemeId) {
  document.documentElement.dataset.theme = id;
  try {
    localStorage.setItem(KEY, id);
  } catch {
    // Storage is off: it lasts until the page is closed.
  }
  for (const listener of listeners) listener();
}

/** For `useSyncExternalStore`; follows a choice made in another tab too. */
export function onThemeChange(listener: () => void) {
  const fromAnotherTab = (event: StorageEvent) => {
    if (event.key !== KEY) return;
    document.documentElement.dataset.theme = known(event.newValue);
    listener();
  };
  listeners.add(listener);
  window.addEventListener("storage", fromAnotherTab);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", fromAnotherTab);
  };
}
