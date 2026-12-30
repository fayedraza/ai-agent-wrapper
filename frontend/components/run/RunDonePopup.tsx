"use client";

import type { RunView } from "@/lib/runs-api";
import { PRIMARY_BUTTON, SECONDARY_BUTTON } from "./buttons";

/**
 * Says that the run being watched has just ended, and what to do next. It
 * floats over the page and never blocks it or takes the keyboard: the run
 * may end while something else is being typed or read.
 */
export default function RunDonePopup({
  run,
  hasFiles,
  onReview,
  onSave,
  onClose,
}: {
  run: RunView;
  hasFiles: boolean;
  onReview: () => void;
  onSave: () => void;
  onClose: () => void;
}) {
  const completed = run.agents.filter((agent) => agent.status === "completed").length;
  const all = completed === run.agents.length;
  return (
    <div
      role="group"
      aria-label="What to do next"
      aria-live="polite"
      data-testid="run-done"
      className="fixed bottom-space-5 right-space-5 z-50 w-[360px] max-w-[calc(100vw-32px)] rounded-md border border-accent-edge bg-surface px-space-5 py-space-4 text-small text-text1 shadow-[0_8px_30px_rgba(0,0,0,.25)] dark:bg-surface-dark dark:text-text1-dark"
    >
      <p className="text-[15px] font-semibold">{all ? "Your run is done" : "Your run has ended"}</p>
      <p className="mt-space-1">
        {all
          ? `All ${run.agents.length} agents finished.`
          : `${completed} of ${run.agents.length} agents finished; the others failed or were stopped.`}
      </p>
      {hasFiles ? (
        <p className="mt-space-1">Next: review the files, write them to your project, then push to GitHub.</p>
      ) : (
        <p className="mt-space-1">You can save its results as files in your project.</p>
      )}
      <div className="mt-space-3 flex flex-wrap gap-space-2">
        {hasFiles && (
          <button type="button" onClick={onReview} className={PRIMARY_BUTTON}>
            Review the files
          </button>
        )}
        <button type="button" onClick={onSave} className={hasFiles ? SECONDARY_BUTTON : PRIMARY_BUTTON}>
          Save this run
        </button>
        <button type="button" onClick={onClose} className={SECONDARY_BUTTON}>
          Not now
        </button>
      </div>
    </div>
  );
}
