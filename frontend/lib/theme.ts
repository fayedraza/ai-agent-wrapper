/** The app's colours: a colour theme, and light or dark. Both are chosen in
 * Settings, kept in this browser, and set on <html> as `data-theme` and
 * `data-mode` (colours in `app/themes.css`). */

export const THEMES = [
  { id: "gold", name: "White and gold" },
  { id: "green", name: "Green" },
  { id: "blue", name: "Blue" },
  { id: "purple", name: "Purple" },
] as const;

/** "system" follows the computer. */
export const MODES = [
  { id: "light", name: "Light" },
  { id: "dark", name: "Dark" },
  { id: "system", name: "Match my computer" },
] as const;

export type ThemeId = (typeof THEMES)[number]["id"];
export type ModeId = (typeof MODES)[number]["id"];

const THEME_KEY = "claude-wrapper-theme";
const MODE_KEY = "claude-wrapper-mode";
const CHANGED = "claude-wrapper-colors";

/** Runs before the page is drawn, so it never shows other colours first, and
 * again whenever a choice or the computer's setting changes. The choices
 * themselves are kept on <html> too, for when storage is off. */
export const THEME_SCRIPT = `(function(){
var d=document.documentElement,dark=matchMedia("(prefers-color-scheme: dark)");
function read(k){try{return localStorage.getItem(k)}catch(e){return null}}
function pick(v,all){return all.indexOf(v)<0?all[0]:v}
function show(){var m=d.dataset.modeChoice;d.dataset.mode=m==="dark"||(m==="system"&&dark.matches)?"dark":"light"}
function load(){
d.dataset.theme=pick(read("${THEME_KEY}"),${JSON.stringify(THEMES.map((theme) => theme.id))});
d.dataset.modeChoice=pick(read("${MODE_KEY}"),${JSON.stringify(MODES.map((mode) => mode.id))});
show()}
load();
dark.addEventListener("change",show);
addEventListener("${CHANGED}",show);
addEventListener("storage",function(e){if(e.key==="${THEME_KEY}"||e.key==="${MODE_KEY}"){load();dispatchEvent(new Event("${CHANGED}"))}});
})()`;

export function currentTheme(): ThemeId {
  return THEMES.find((theme) => theme.id === document.documentElement.dataset.theme)?.id ?? THEMES[0].id;
}

export function currentMode(): ModeId {
  return MODES.find((mode) => mode.id === document.documentElement.dataset.modeChoice)?.id ?? MODES[0].id;
}

function choose(name: "theme" | "modeChoice", key: string, value: string) {
  document.documentElement.dataset[name] = value;
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage is off: it lasts until the page is closed.
  }
  window.dispatchEvent(new Event(CHANGED));
}

export const chooseTheme = (id: ThemeId) => choose("theme", THEME_KEY, id);
export const chooseMode = (id: ModeId) => choose("modeChoice", MODE_KEY, id);

/** For `useSyncExternalStore`; also told of a choice made in another tab. */
export function onColorsChange(listener: () => void) {
  window.addEventListener(CHANGED, listener);
  return () => window.removeEventListener(CHANGED, listener);
}
