import { TERMINAL_STATUSES, type RunView } from "@/lib/runs-api";

/** What the browser tab shows about the run on the page. */
export type TabState = "running" | "question" | "trouble" | "completed" | "failed" | "cancelled";

const YELLOW = "#FFC933";
const DARK = "#2B2108";
const line = (d: string, color: string) =>
  `<path d="${d}" fill="none" stroke="${color}" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>`;
const dot = (color: string) => `<circle cx="16" cy="24" r="2.3" fill="${color}"/>`;

// The logo's plane, as on an agent's route (`PlaneIcon`).
const PLANE = `<path transform="translate(3.5 3.5) scale(1.04)" fill="${DARK}" d="M22 12c0-.8-.7-1.4-1.5-1.4h-5.2L10.6 3H8.4l2.4 7.6H5.6L3.8 8H2l1.2 4L2 16h1.8l1.8-2.6h5.2L8.4 21h2.2l4.7-7.6h5.2c.8 0 1.5-.6 1.5-1.4Z"/>`;

/** Each state has its own shape as well as its colour. */
const STATES: Record<TabState, { title: string; tile: string; mark: string }> = {
  running: { title: "Running", tile: YELLOW, mark: PLANE },
  question: { title: "Question for you", tile: YELLOW, mark: line("M11 12.2a5 5 0 1 1 7.6 4.3c-1.8 1.1-2.6 1.9-2.6 3", DARK) + dot(DARK) },
  trouble: { title: "Needs a decision", tile: YELLOW, mark: line("M16 7.5v10.5", DARK) + dot(DARK) },
  completed: { title: "Done", tile: "#1F9D55", mark: line("M9 16.8l4.8 4.8L23.2 11", "#FFFFFF") },
  failed: { title: "Failed", tile: "#D23B2B", mark: line("M10.5 10.5l11 11M21.5 10.5l-11 11", "#FFFFFF") },
  cancelled: { title: "Stopped", tile: "#6B6B7D", mark: `<rect x="10.5" y="10.5" width="11" height="11" rx="2" fill="#FFFFFF"/>` },
};

/** The run's state for the tab. A question comes before anything else still
 * going on: it is what the run is waiting for. */
export function tabStateOf(run: RunView): TabState {
  if (TERMINAL_STATUSES.has(run.status)) return run.status as TabState;
  if (run.agents.some((agent) => agent.status === "waiting_input")) return "question";
  if (run.agents.some((agent) => agent.status === "trouble")) return "trouble";
  return "running";
}

const OWN = "data-run-state";

/** Show `state` as the tab's icon and title; returns how to put the app's
 * own back. */
export function showTabState(state: TabState): () => void {
  const { title, tile, mark } = STATES[state];
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="${tile}"/>${mark}</svg>`;
  // The app's own icons are set aside, not removed: React put them there.
  const own = Array.from(document.querySelectorAll<HTMLLinkElement>(`link[rel="icon"]:not([${OWN}])`));
  for (const link of own) link.rel = "app-icon";
  const link = document.createElement("link");
  link.rel = "icon";
  link.type = "image/svg+xml";
  link.setAttribute(OWN, state);
  link.href = `data:image/svg+xml,${encodeURIComponent(svg)}`;
  document.head.append(link);
  const before = document.title;
  document.title = `${title} · ${before}`;
  return () => {
    link.remove();
    for (const icon of own) icon.rel = "icon";
    document.title = before;
  };
}
