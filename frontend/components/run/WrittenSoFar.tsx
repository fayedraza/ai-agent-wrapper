"use client";

import { useEffect, useState } from "react";

import { isAbortError } from "@/lib/api-fetch";
import { readWritten } from "@/lib/runs-api";
import { SECONDARY_BUTTON } from "./buttons";
import Markdown from "./Markdown";

/**
 * Everything an agent has written up to its last pause, on demand: a draft
 * it showed with a question stays readable after the question is answered.
 */
export default function WrittenSoFar({ runId, agentId, version }: { runId: string; agentId: string; version: number }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    readWritten(runId, agentId, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setText(next);
        setError(null);
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Reading its text failed.");
      });
    return () => controller.abort();
    // Read again after each pause: there is more then.
  }, [open, runId, agentId, version]);

  return (
    <div className="mt-space-2">
      <button type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)} className={SECONDARY_BUTTON}>
        {open ? "Hide what it has written" : "Show what it has written"}
        <span className="sr-only"> ({agentId})</span>
      </button>
      {open && (
        <div
          role="group"
          aria-label={`Written so far by ${agentId}`}
          tabIndex={0}
          className="mt-space-2 max-h-[420px] overflow-y-auto rounded-sm border border-black/10 p-space-3 text-small text-text1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge dark:border-white/10 dark:text-text1-dark"
        >
          {error ? (
            <p role="alert" className="text-status-failed dark:text-status-failed-dark">
              {error}
            </p>
          ) : text === null ? (
            <p>Reading…</p>
          ) : text.trim() ? (
            <Markdown text={text} />
          ) : (
            <p>Nothing yet.</p>
          )}
        </div>
      )}
    </div>
  );
}
