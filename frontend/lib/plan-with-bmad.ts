/** The "Plan with BMad" switch (Story 2.4), off by default. Kept in this
 * browser, like the colours. */

const KEY = "claude-wrapper-plan-with-bmad";
const CHANGED = "claude-wrapper-plan-with-bmad";

// For when storage is off: the choice then lasts until the page is closed.
let unsaved: boolean | null = null;

export function planWithBmad(): boolean {
  if (unsaved !== null) return unsaved;
  try {
    return localStorage.getItem(KEY) === "on";
  } catch {
    return false;
  }
}

export function choosePlanWithBmad(on: boolean) {
  try {
    localStorage.setItem(KEY, on ? "on" : "off");
    unsaved = null;
  } catch {
    unsaved = on;
  }
  window.dispatchEvent(new Event(CHANGED));
}

/** For `useSyncExternalStore`. */
export function onPlanWithBmadChange(listener: () => void) {
  window.addEventListener(CHANGED, listener);
  return () => window.removeEventListener(CHANGED, listener);
}
