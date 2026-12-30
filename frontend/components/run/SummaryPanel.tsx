"use client";

import { useEffect, useState, type ReactNode } from "react";

import { isAbortError } from "@/lib/api-fetch";
import { formatDuration, formatTokenCount } from "@/lib/format";
import { difference, tokensUsed } from "@/lib/run-summary";
import { listChanges, type FileChange, type RunAgentView, type RunChanges, type RunView } from "@/lib/runs-api";
import { agentTiming, runTiming } from "@/lib/timing";
import { SECONDARY_BUTTON } from "./buttons";
import LineCounts, { totalLines } from "./LineCounts";
import { STATUS_STYLES } from "./StatusChip";
import { cancelledOf, longestPathSeconds, NONE_YET, runEndOf } from "./telemetry";

const FOCUS =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2";
const CELL = "border-t border-black/10 px-space-2 py-space-2 text-left align-top dark:border-white/10";

const CHANGE_LABELS: Record<FileChange["operation"], Record<FileChange["now"], string>> = {
  created: { unchanged: "Created", changed: "Created, then changed", missing: "Created, then deleted" },
  modified: { unchanged: "Modified", changed: "Modified, then changed again", missing: "Modified, then deleted" },
};

const sum = (values: (number | null | undefined)[]) => values.reduce<number>((total, value) => total + (value ?? 0), 0);

/** "7.2k of 5k" and, below it, how far off that was. */
function Compared({
  actual,
  estimate,
  format,
  atLeast = false,
}: {
  actual: number | null;
  estimate: number | null | undefined;
  format: (value: number) => string;
  atLeast?: boolean;
}) {
  const off = difference(actual, estimate);
  return (
    <>
      {actual === null ? NONE_YET : `${atLeast ? "at least " : ""}${format(actual)}`}
      <span className="text-text2 dark:text-text2-dark"> / {estimate == null ? "no estimate" : format(estimate)}</span>
      {off && <span className="block font-semibold">{off}</span>}
    </>
  );
}

/** Files with their lines added and removed, and the total above them. */
function FileList<File extends { path: string; added?: number | null; removed?: number | null }>({
  label,
  files,
  children,
}: {
  label: string;
  files: File[];
  children: (file: File) => ReactNode;
}) {
  return (
    <details open={files.length <= 12} className="mt-space-1">
      <summary className={`cursor-pointer ${FOCUS}`}>
        {files.length === 1 ? "1 file" : `${files.length} files`} <LineCounts {...totalLines(files)} />
      </summary>
      <ul aria-label={label} className="mt-space-1 flex flex-col gap-space-1">
        {files.map((file) => (
          <li key={file.path}>
            <span className="break-all font-mono text-label">{file.path}</span>{" "}
            <LineCounts added={file.added} removed={file.removed} />
            {children(file)}
          </li>
        ))}
      </ul>
    </details>
  );
}

/**
 * How a finished run went (Epic 5): estimate against actual per agent and in
 * all, tokens spent on cancelled work on their own, the files it changed,
 * and a replay of each agent's route.
 */
export default function SummaryPanel({
  runId,
  run,
  written,
  onReplay,
}: {
  runId: string;
  run: RunView;
  /** Changes whenever files are written, so the list is read again. */
  written: number;
  onReplay: (agentId: string, opener: HTMLButtonElement) => void;
}) {
  const [open, setOpen] = useState(false);
  const [changes, setChanges] = useState<RunChanges | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    listChanges(runId, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setChanges(next);
        setError(null);
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Reading the changes failed.");
      });
    return () => controller.abort();
  }, [open, runId, written]);

  const end = runEndOf(run) ?? Date.parse(run.finished_at ?? "");
  const fresh = run.agents.filter((agent) => !agent.kept_from);
  const completed = fresh.filter((agent) => agent.status === "completed");
  const unfinished = fresh.length - completed.length;
  const timeOf = (agent: RunAgentView) => (agent.started_at ? (agentTiming(agent, end, end)?.working ?? null) : null);
  const cancelled = sum(run.agents.map(cancelledOf));
  const pending = changes?.pending ?? [];

  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls="summary-panel"
        onClick={() => setOpen((value) => !value)}
        className={SECONDARY_BUTTON}
      >
        {open ? "Close summary" : "Summary"}
      </button>
      <section
        id="summary-panel"
        aria-label="Summary"
        hidden={!open}
        className="order-last w-full rounded-md border border-black/10 bg-surface px-space-5 py-space-4 text-small text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark"
      >
        {open && (
          <>
            <h3 className="font-semibold">Used / estimated</h3>
            <div tabIndex={0} role="group" aria-label="Used and estimated, per agent" className={`mt-space-2 overflow-x-auto ${FOCUS}`}>
              <table className="w-full border-collapse text-label">
                <thead>
                  <tr>
                    {["Agent", "Tokens", "Time", "Route"].map((name) => (
                      <th key={name} scope="col" className="px-space-2 pb-space-1 text-left font-semibold">
                        {name}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {run.agents.map((agent) => (
                    <tr key={agent.agent_id} data-testid={`summary-${agent.agent_id}`}>
                      <th scope="row" className={`${CELL} break-words font-semibold`}>
                        {agent.agent_id}
                        {agent.status !== "completed" && (
                          <span className="block font-normal text-text2 dark:text-text2-dark">
                            {STATUS_STYLES[agent.status ?? "planned"].label}
                          </span>
                        )}
                      </th>
                      {agent.kept_from ? (
                        <td colSpan={2} className={CELL}>
                          Kept from an earlier run: nothing new was used.
                        </td>
                      ) : (
                        <>
                          <td className={CELL}>
                            <Compared
                              actual={tokensUsed(agent)}
                              estimate={agent.estimated_tokens}
                              format={formatTokenCount}
                              atLeast={Boolean(agent.tokens_estimated)}
                            />
                          </td>
                          <td className={CELL}>
                            <Compared actual={timeOf(agent)} estimate={agent.estimated_duration_seconds} format={formatDuration} />
                          </td>
                        </>
                      )}
                      <td className={CELL}>
                        {(agent.entered_nodes ?? []).length > 0 ? (
                          <button
                            type="button"
                            aria-label={`Replay ${agent.agent_id}`}
                            onClick={(event) => onReplay(agent.agent_id, event.currentTarget)}
                            className={SECONDARY_BUTTON}
                          >
                            Replay
                          </button>
                        ) : (
                          <span className="text-text2 dark:text-text2-dark">not reported</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr data-testid="summary-total" className="font-semibold">
                    <th scope="row" className={`${CELL} font-semibold`}>
                      {unfinished > 0 ? "Finished agents" : "All agents"}
                    </th>
                    <td className={CELL}>
                      <Compared
                        actual={completed.length ? sum(completed.map(tokensUsed)) : null}
                        estimate={
                          completed.some((agent) => agent.estimated_tokens != null)
                            ? sum(completed.map((agent) => agent.estimated_tokens))
                            : null
                        }
                        format={formatTokenCount}
                        atLeast={completed.some((agent) => agent.tokens_estimated)}
                      />
                    </td>
                    <td className={CELL} colSpan={2}>
                      {/* Agents run side by side, so times aren't added up. A
                          run that was cut short isn't comparable. */}
                      <Compared
                        actual={runTiming(fresh, end, true)?.working ?? null}
                        estimate={
                          unfinished === 0 && completed.some((agent) => agent.estimated_duration_seconds != null)
                            ? longestPathSeconds(fresh)
                            : null
                        }
                        format={formatDuration}
                      />
                    </td>
                  </tr>
                </tfoot>
              </table>
            </div>
            <p className="mt-space-2 text-label text-text2 dark:text-text2-dark">
              Time leaves out waiting for you. Agents work side by side, so the total is shorter than the sum.
            </p>
            <p data-testid="summary-cancelled" className="mt-space-3">
              <span className="font-semibold">Cancelled work:</span>{" "}
              {cancelled > 0 ? `at least ${cancelled.toLocaleString()} tokens, not included above` : "0 tokens"}
            </p>

            <h3 className="mt-space-4 font-semibold">Files changed</h3>
            {error ? (
              <p role="alert" className="mt-space-1 text-status-failed dark:text-status-failed-dark">
                {error}
              </p>
            ) : changes === null ? (
              <p className="mt-space-1">Reading the project…</p>
            ) : changes.changes.length === 0 ? (
              <p className="mt-space-1">No files were written from this run. Agents only propose files; you write them with Review files.</p>
            ) : (
              <FileList label="Files changed" files={changes.changes}>
                {(change) => (
                    <span className="block text-label text-text2 dark:text-text2-dark">
                      {CHANGE_LABELS[change.operation][change.now]} · by {change.contributors[0]}
                      {change.contributors.length > 1 && `, correcting ${change.contributors.slice(1).join(", ")}`}
                    </span>
                )}
              </FileList>
            )}
            {!error && pending.length > 0 && (
              <>
                <h3 className="mt-space-4 font-semibold">Proposed, not written yet</h3>
                <FileList label="Proposed, not written yet" files={pending}>
                  {(change) => (
                    <span className="block text-label text-text2 dark:text-text2-dark">
                      {change.operation === "create" ? "New file" : "Changes an existing file"} · from {change.agent_id}
                    </span>
                  )}
                </FileList>
              </>
            )}
          </>
        )}
      </section>
    </>
  );
}
