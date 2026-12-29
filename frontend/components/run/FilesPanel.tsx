"use client";

import { useEffect, useRef, useState } from "react";

import { isAbortError } from "@/lib/api-fetch";
import { reviewFiles, writeFiles, type FilesReview, type ProposedFile } from "@/lib/runs-api";
import { PRIMARY_BUTTON, SECONDARY_BUTTON } from "./buttons";

const FOCUS =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent focus-visible:outline-offset-2";

const STATE_LABELS: Record<ProposedFile["state"], string> = {
  new: "New file",
  changed: "Changes an existing file",
  same: "Already in the project",
  incomplete: "Incomplete",
  refused: "Can't be written",
};

const SINCE_LABELS = { unchanged: "written", changed: "written, then changed", missing: "written, but gone now" };

const keyOf = (file: { agent_id: string; path: string }) => `${file.agent_id}\n${file.path}`;

const count = (n: number) => (n === 1 ? "1 file" : `${n} files`);

function Diff({ text }: { text: string }) {
  return (
    <>
      {text.split("\n").map((line, index) => {
        const heading = index < 2 || line.startsWith("@@");
        const tone = heading
          ? "text-text2 dark:text-text2-dark"
          : line.startsWith("+")
            ? "bg-status-completed/15"
            : line.startsWith("-")
              ? "bg-status-failed/15"
              : "";
        return (
          <span key={index} className={`block ${tone}`}>
            {line || " "}
          </span>
        );
      })}
    </>
  );
}

interface FileRowProps {
  file: ProposedFile;
  ticked: boolean;
  /** While files are being written, nothing can be changed. */
  locked: boolean;
  onTick: (on: boolean) => void;
}

function FileRow({ file, ticked, locked, onTick }: FileRowProps) {
  // Long files are drawn only once they are opened.
  const [shown, setShown] = useState(false);
  const name = `${file.path} from ${file.agent_id}`;
  return (
    <li className="border-t border-black/10 py-space-2 first:border-t-0 dark:border-white/10">
      <label className={`flex items-start gap-space-2 ${file.can_apply ? "cursor-pointer" : ""}`}>
        <input
          type="checkbox"
          aria-label={`Write ${name}`}
          checked={ticked}
          disabled={!file.can_apply || locked}
          onChange={(event) => onTick(event.target.checked)}
          className={`mt-[2px] h-[16px] w-[16px] flex-shrink-0 accent-accent ${FOCUS}`}
        />
        <span className="min-w-0">
          <span className="break-all font-mono">{file.path || "(no path)"}</span>
          <span className="block text-label text-text2 dark:text-text2-dark">
            {STATE_LABELS[file.state]} · from {file.agent_id}
          </span>
        </span>
      </label>
      <div className="ml-[24px]">
        {file.also_from.length > 0 && (
          <p className="mt-space-1">
            Also proposed by{" "}
            {file.also_from
              .map((other) => (other.path === file.path ? other.agent_id : `${other.agent_id} as ${other.path}`))
              .join(", ")}
            . Choose one.
          </p>
        )}
        {file.notes.map((note) => (
          <p key={note} className="mt-space-1 break-words">
            {note}
          </p>
        ))}
        <details className="mt-space-1" onToggle={(event) => setShown(event.currentTarget.open)}>
          <summary className={`cursor-pointer ${FOCUS}`}>
            {file.diff !== null ? "Show changes" : "Show content"}
            <span className="sr-only"> of {name}</span>
          </summary>
          {file.state === "changed" && file.diff === null && (
            <p className="mt-space-1">Too long to compare here. This is the whole new file.</p>
          )}
          <pre
            tabIndex={0}
            aria-label={`${file.diff !== null ? "Changes to" : "Content of"} ${name}`}
            className={`mt-space-1 max-h-[360px] overflow-auto rounded-sm border border-black/10 p-space-2 font-mono text-label dark:border-white/10 ${FOCUS}`}
          >
            {shown && (file.diff ? <Diff text={file.diff} /> : file.content || "(empty file)")}
          </pre>
        </details>
      </div>
    </li>
  );
}

/**
 * Review the files a finished run proposes and write the ticked ones into
 * the project (Story 6.1). Nothing is written before the confirm, and the
 * app never runs, tests, commits or pushes them.
 */
export default function FilesPanel({ runId, onWritten }: { runId: string; onWritten: () => void }) {
  const [open, setOpen] = useState(false);
  const [review, setReview] = useState<FilesReview | null>(null);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  // What was ticked, as it was reviewed, when the list is read again after a
  // failed write: files that are still the same stay ticked.
  const keepTicks = useRef<ReadonlyMap<string, ProposedFile> | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const writeRef = useRef<HTMLButtonElement>(null);
  const errorRef = useRef<HTMLParagraphElement>(null);
  const focusError = useRef(false);
  const doneRef = useRef<HTMLParagraphElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    reviewFiles(runId, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setReview(next);
        setLoadFailed(false);
        const kept = keepTicks.current;
        keepTicks.current = null;
        const starts = (file: ProposedFile) => {
          if (kept === null) return file.ticked;
          const before = kept.get(keyOf(file));
          return (
            file.can_apply && before?.content_hash === file.content_hash && before.disk_hash === file.disk_hash
          );
        };
        setTicked(new Set(next.files.filter(starts).map(keyOf)));
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        setLoadFailed(true);
        setError(err instanceof Error ? err.message : "Reading the files failed.");
      });
    return () => controller.abort();
  }, [open, runId, attempt]);

  // The button that had focus is gone in both cases.
  useEffect(() => {
    if (done !== null) doneRef.current?.focus();
  }, [done]);
  useEffect(() => {
    if (error === null || !focusError.current) return;
    focusError.current = false;
    errorRef.current?.focus();
  }, [error, writing]);
  useEffect(() => {
    if (confirming) confirmRef.current?.focus();
  }, [confirming]);

  const files = review?.files ?? [];
  const chosen = files.filter((file) => file.can_apply && ticked.has(keyOf(file)));
  const replaced = chosen.filter((file) => file.state === "changed").length;

  function reload() {
    setReview(null);
    setConfirming(false);
    setAttempt((n) => n + 1);
  }

  function tick(file: ProposedFile, on: boolean) {
    setConfirming(false);
    setDone(null);
    setTicked((before) => {
      const next = new Set(before);
      if (on) {
        // One version per path.
        for (const other of file.also_from) next.delete(keyOf(other));
        next.add(keyOf(file));
      } else {
        next.delete(keyOf(file));
      }
      return next;
    });
  }

  async function write() {
    if (writing) return;
    setWriting(true);
    setError(null);
    try {
      const next = await writeFiles(runId, chosen);
      setReview(next);
      setTicked(new Set());
      setConfirming(false);
      setDone(`Wrote ${count(chosen.length)} to `);
      onWritten();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Writing the files failed.");
      // Whatever went wrong, what is on disk may not be what is shown.
      keepTicks.current = new Map(chosen.map((file) => [keyOf(file), file]));
      reload();
      focusError.current = true;
    }
    setWriting(false);
  }

  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls="files-panel"
        aria-disabled={writing}
        onClick={() => {
          if (writing) return;
          keepTicks.current = null;
          setLoadFailed(false);
          setOpen((value) => !value);
          setReview(null);
          setConfirming(false);
          setError(null);
          setDone(null);
        }}
        className={SECONDARY_BUTTON}
      >
        {open ? "Close files" : "Review files"}
      </button>
      <section
        id="files-panel"
        aria-label="Review files"
        hidden={!open}
        className="order-last w-full rounded-md border border-black/10 bg-surface px-space-5 py-space-4 text-small text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark"
      >
        {done !== null && review && (
          <p ref={doneRef} tabIndex={-1} role="status" className={`mb-space-3 font-semibold ${FOCUS}`}>
            {done}
            <span className="break-all font-mono">{review.project_root}</span>.
          </p>
        )}
        {error && (
          <div className="mb-space-3 flex flex-wrap items-center gap-space-3">
            <p ref={errorRef} tabIndex={-1} role="alert" className="break-words text-status-failed dark:text-status-failed-dark">
              {error}
            </p>
            {review === null && loadFailed && (
              <button
                type="button"
                onClick={() => {
                  setError(null);
                  setLoadFailed(false);
                  reload();
                }}
                className={SECONDARY_BUTTON}
              >
                Try again
              </button>
            )}
          </div>
        )}
        {review === null && !loadFailed && <p>Reading the proposed files…</p>}
        {review && files.length === 0 && <p>No complete files were found in this run&apos;s results.</p>}
        {review && files.length > 0 && (
          <>
            <p>
              Files the agents propose for <span className="break-all font-mono">{review.project_root}</span>. Only the
              ones you tick are written.
            </p>
            <p className="mt-space-1 text-text2 dark:text-text2-dark">
              Claude Wrapper doesn&apos;t run or test this code, and files from different agents may not fit together.
            </p>
            <ul className="mt-space-3">
              {files.map((file) => (
                <FileRow
                  key={keyOf(file)}
                  file={file}
                  ticked={ticked.has(keyOf(file))}
                  locked={writing}
                  onTick={(on) => tick(file, on)}
                />
              ))}
            </ul>
            {confirming ? (
              <div role="group" aria-label="Confirm writing" className="mt-space-4">
                <p>
                  Write {count(chosen.length)} into the project?
                  {replaced > 0 && ` ${count(replaced)} already there will be replaced.`}
                </p>
                <div className="mt-space-2 flex flex-wrap gap-space-2">
                  <button
                    ref={confirmRef}
                    type="button"
                    aria-disabled={writing}
                    onClick={() => void write()}
                    className={PRIMARY_BUTTON}
                  >
                    {writing ? "Writing…" : `Yes, write ${count(chosen.length)}`}
                  </button>
                  <button type="button" onClick={() => {
                      if (writing) return;
                      setConfirming(false);
                      setTimeout(() => writeRef.current?.focus());
                    }} className={SECONDARY_BUTTON}>
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <button
                ref={writeRef}
                type="button"
                aria-disabled={chosen.length === 0}
                onClick={() => {
                  if (chosen.length === 0) return;
                  setError(null);
                  setDone(null);
                  setConfirming(true);
                }}
                className={`mt-space-4 ${PRIMARY_BUTTON}`}
              >
                {chosen.length === 0 ? "Tick files to write" : `Write ${count(chosen.length)}…`}
              </button>
            )}
          </>
        )}
        {review && review.applied.length > 0 && (
          <div className="mt-space-4">
            <h4 className="font-semibold">Written from this run</h4>
            <ul aria-label="Written from this run" className="mt-space-1">
              {review.applied.map((file) => (
                <li key={file.path}>
                  <span className="break-all font-mono">{file.path}</span> ({SINCE_LABELS[file.now]})
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </>
  );
}
