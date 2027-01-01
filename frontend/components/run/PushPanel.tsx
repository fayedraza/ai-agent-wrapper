"use client";

import { useEffect, useId, useRef, useState } from "react";

import { isAbortError, PROJECT_CHANGED_EVENT } from "@/lib/api-fetch";
import { previewPush, pushRun, type PushFile, type PushPreview, type PushRequest, type PushStep } from "@/lib/runs-api";
import { PRIMARY_BUTTON, SECONDARY_BUTTON } from "./buttons";

const FOCUS =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2";
const FIELD = `mt-space-1 w-full rounded-sm border border-black/15 bg-surface px-space-3 py-space-2 text-small text-text1 dark:border-white/15 dark:bg-surface-dark dark:text-text1-dark ${FOCUS}`;
const LINK = `break-all text-accent-ink underline ${FOCUS}`;
const CHECK = `mt-[2px] h-[16px] w-[16px] flex-shrink-0 accent-accent ${FOCUS}`;

const NEW_REPO = "\nnew";

const STEP_LABELS: Record<PushStep, string> = {
  create: "Repo created",
  connect: "Repo connected",
  branch: "Branch created",
  commit: "Files committed",
  push: "Pushed",
  pull_request: "Pull request opened",
};

/** Nothing to do for it: only listed so the run's files are complete. */
const isCommitted = (file: PushFile) => !file.can_push && file.notes.includes("Already committed.");

const count = (n: number) => (n === 1 ? "1 file" : `${n} files`);

interface Form {
  /** A remote's name, or NEW_REPO. */
  target: string;
  repo: string;
  isPrivate: boolean;
  branch: string;
  /** Commit and push directly to the current non-default branch (e.g. an open PR). */
  sameBranch: boolean;
  message: string;
  pullRequest: boolean;
  ticked: ReadonlySet<string>;
  anyway: ReadonlySet<string>;
}

function canUseSameBranch(preview: PushPreview, target: string): boolean {
  if (target === NEW_REPO || !preview.has_commits || preview.made_branch !== null || !preview.branch) return false;
  const remote = preview.remotes.find((r) => r.name === target);
  if (!remote) return false;
  if (remote.default_branch) return preview.branch !== remote.default_branch;
  return preview.branch !== "main" && preview.branch !== "master";
}

function startForm(preview: PushPreview, before: Form | null): Form {
  const canCreate = preview.account.login !== null;
  const known = before !== null && (before.target === NEW_REPO ? canCreate : preview.remotes.some((r) => r.name === before.target));
  // A repo a failed push made and connected is the one to go on with,
  // unless another place was chosen since.
  const last = preview.last;
  const made =
    last && !last.done && !last.dropped && last.steps.includes("connect") && (before === null || before.target === NEW_REPO)
      ? (preview.remotes.find((r) => r.name === last.remote)?.name ?? null)
      : null;
  const pushable = new Set(preview.files.filter((file) => file.can_push).map((file) => file.path));
  const target = made ?? (known ? before.target : (preview.remotes[0]?.name ?? NEW_REPO));
  const selectedRemote = preview.remotes.find((r) => r.name === target);
  const allowSame = canUseSameBranch(preview, target);
  const defaultSame = allowSame && Boolean(selectedRemote?.open_pr_url);
  return {
    target,
    repo: before?.repo ?? preview.suggested_repo,
    isPrivate: before?.isPrivate ?? true,
    branch: before?.branch ?? preview.suggested_branch,
    sameBranch: before !== null ? (allowSame && before.sameBranch) : defaultSame,
    message: before?.message ?? preview.suggested_message,
    // Into an existing repo, changes go through a pull request.
    pullRequest: before?.pullRequest ?? true,
    ticked: before
      ? new Set([...before.ticked].filter((path) => pushable.has(path)))
      : new Set(preview.files.filter((file) => file.ticked && file.secrets.length === 0).map((file) => file.path)),
    // Never carried over: the file may have changed.
    anyway: new Set(),
  };
}

const toggled = (set: ReadonlySet<string>, item: string, on: boolean) => {
  const next = new Set(set);
  if (on) next.add(item);
  else next.delete(item);
  return next;
};

/**
 * Commit the files written from a run and push them (Story 6.2). Shows the
 * account, repo, branch, message and every file first; nothing happens
 * before the confirm.
 */
export default function PushPanel({
  runId,
  startOpen = false,
  loadPreview,
  submitPush,
}: {
  runId: string;
  startOpen?: boolean;
  loadPreview?: (signal?: AbortSignal) => Promise<PushPreview>;
  submitPush?: (request: PushRequest) => Promise<PushPreview>;
}) {
  const [open, setOpen] = useState(startOpen);
  const [preview, setPreview] = useState<PushPreview | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const startRef = useRef<HTMLButtonElement>(null);
  const sectionRef = useRef<HTMLElement>(null);
  const messageRef = useRef<HTMLParagraphElement>(null);
  const loadPreviewRef = useRef(loadPreview);
  const submitPushRef = useRef(submitPush);
  useEffect(() => {
    loadPreviewRef.current = loadPreview;
    submitPushRef.current = submitPush;
  });
  useEffect(() => {
    if (startOpen) sectionRef.current?.focus();
  }, [startOpen]);
  // Set when a push ends: the button that had focus is gone, so the result
  // gets it as soon as it is drawn.
  const focusResult = useRef(false);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const fetchPreview = loadPreviewRef.current
      ? loadPreviewRef.current(controller.signal)
      : previewPush(runId, controller.signal);
    fetchPreview
      .then((next) => {
        if (controller.signal.aborted) return;
        setPreview(next);
        // Outside a repo there is nothing to fill in yet.
        setForm((before) => (next.not_a_repo ? null : startForm(next, before)));
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Reading the project failed.");
      });
    return () => controller.abort();
  }, [open, runId, attempt]);

  useEffect(() => {
    if (confirming) confirmRef.current?.focus();
  }, [confirming]);

  useEffect(() => {
    if (working || !focusResult.current || (preview === null && error === null)) return;
    focusResult.current = false;
    (messageRef.current ?? sectionRef.current)?.focus();
  }, [working, preview, error]);

  function checkAgain() {
    setError(null);
    reload();
  }

  function reload() {
    setConfirming(false);
    setPreview(null);
    setAttempt((n) => n + 1);
  }

  async function send(request: PushRequest) {
    if (working) return;
    focusResult.current = true;
    setWorking(true);
    setError(null);
    try {
      const next = submitPushRef.current ? await submitPushRef.current(request) : await pushRun(runId, request);
      setPreview(next);
      setForm(startForm(next, null));
      setConfirming(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Pushing failed.");
      // Some steps may be done: show where it stands.
      reload();
    }
    setWorking(false);
    window.dispatchEvent(new Event(PROJECT_CHANGED_EVENT));
  }

  function change(changes: Partial<Form>) {
    setConfirming(false);
    setForm((before) => before && { ...before, ...changes });
  }

  const last = preview?.last ?? null;
  // Committed but not all the way there: only the rest is left to do.
  const unfinished = last !== null && last.commit !== null && !last.done && !last.dropped;

  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls="push-panel"
        aria-disabled={working}
        onClick={() => {
          if (working) return;
          setOpen((value) => !value);
          setPreview(null);
          setForm(null);
          setConfirming(false);
          setError(null);
        }}
        className={SECONDARY_BUTTON}
      >
        {open ? "Close push" : "Push to GitHub"}
      </button>
      <section
        ref={sectionRef}
        tabIndex={-1}
        id="push-panel"
        aria-label="Push to GitHub"
        hidden={!open}
        className="focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge order-last w-full rounded-md border border-black/10 bg-surface px-space-5 py-space-4 text-small text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark"
      >
        {error && (
          <p
            ref={messageRef}
            tabIndex={-1}
            role="alert"
            className={`mb-space-3 whitespace-pre-wrap break-words text-status-failed dark:text-status-failed-dark ${FOCUS}`}
          >
            {error}
          </p>
        )}
        {preview === null && !error && <p>Reading the project…</p>}
        {preview === null && error && !working && (
          <button
            type="button"
            onClick={checkAgain}
            className={SECONDARY_BUTTON}
          >
            Try again
          </button>
        )}
        {preview && (
          <>
            {last && (last.done || last.steps.length > 0 || (last.error && !error)) && (
              <div className="mb-space-4">
                <p
                  ref={error ? undefined : messageRef}
                  tabIndex={-1}
                  role={last.done && !error ? "status" : undefined}
                  className={`font-semibold ${FOCUS}`}
                >
                  {last.done
                    ? `Pushed ${count(last.files.length)} to ${last.branch}.`
                    : last.dropped
                      ? "The last push was stopped."
                      : "The last push didn't finish."}
                </p>
                <ul aria-label="Finished steps" className="mt-space-1">
                  {last.steps.map((step) => (
                    <li key={step}>✓ {STEP_LABELS[step]}</li>
                  ))}
                </ul>
                {!last.done && last.error && !error && (
                  <p className="mt-space-1 whitespace-pre-wrap break-words">{last.error}</p>
                )}
                {[last.repo_url, last.pull_request_url]
                  .filter((url): url is string => !!url && url.startsWith("https://"))
                  .map((url) => (
                    <p key={url} className="mt-space-1">
                      <a href={url} target="_blank" rel="noopener noreferrer" className={LINK}>
                        {url}
                      </a>
                    </p>
                  ))}
                {last.dropped && last.commit && !last.steps.includes("push") && (
                  <p className="mt-space-1">
                    Its commit is on your branch <span className="break-all font-mono">{last.branch}</span>. You can push it
                    from your terminal.
                  </p>
                )}
                {last.earlier.length > 0 && (
                  <details className="mt-space-1">
                    <summary className={`cursor-pointer ${FOCUS}`}>Earlier pushes</summary>
                    <ul className="mt-space-1">
                      {last.earlier.map((push, index) => (
                        <li key={index} className="break-all">
                          {push.branch}
                          {[push.repo_url, push.pull_request_url]
                            .filter((url): url is string => !!url && url.startsWith("https://"))
                            .map((url) => (
                              <a key={url} href={url} target="_blank" rel="noopener noreferrer" className={`ml-space-2 ${LINK}`}>
                                {url}
                              </a>
                            ))}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </div>
            )}
            {preview.running ? (
              <>
                <p>This push is still running.</p>
                <button type="button" onClick={checkAgain} className={`mt-space-3 ${SECONDARY_BUTTON}`}>
                  Check again
                </button>
              </>
            ) : unfinished ? (
              <div className="flex flex-wrap gap-space-2">
                <button
                  type="button"
                  aria-disabled={working}
                  onClick={() => void send({ resume: true })}
                  className={PRIMARY_BUTTON}
                >
                  {working ? "Working…" : last.steps.includes("push") ? "Retry the pull request" : "Retry the push"}
                </button>
                <button
                  type="button"
                  aria-disabled={working}
                  onClick={() => void send({ drop: true })}
                  className={SECONDARY_BUTTON}
                >
                  {last.steps.includes("push") ? "Finish without it" : "Stop this push"}
                </button>
              </div>
            ) : preview.not_a_repo ? (
              <>
                <p>{preview.problem}</p>
                <button
                  type="button"
                  aria-disabled={working}
                  onClick={() => void send({ init: true })}
                  className={`mt-space-3 ${PRIMARY_BUTTON}`}
                >
                  Create a git repo here
                </button>
              </>
            ) : preview.problem ? (
              <>
                <p className="break-words">{preview.problem}</p>
                <button type="button" onClick={checkAgain} className={`mt-space-3 ${SECONDARY_BUTTON}`}>
                  Check again
                </button>
              </>
            ) : !preview.files.some((file) => file.can_push) ? (
              <p>There is nothing new to push from this run.</p>
            ) : (
              form && renderForm(preview, form)
            )}
          </>
        )}
      </section>
    </>
  );

  function renderForm(shown: PushPreview, values: Form) {
    const { login, other_accounts: others, problem } = shown.account;
    const creating = values.target === NEW_REPO;
    const remote = shown.remotes.find((r) => r.name === values.target);
    const allowSameBranch = canUseSameBranch(shown, values.target);
    const useSameBranch = allowSameBranch && values.sameBranch;
    const existingPr = useSameBranch && remote?.open_pr_url ? remote : null;
    const newBranch = shown.has_commits && shown.made_branch === null && !useSameBranch;
    const branch = shown.made_branch ?? (useSameBranch ? (shown.branch ?? "") : shown.has_commits ? values.branch.trim() : (shown.branch ?? ""));
    const base = shown.branch;
    const into = remote?.default_branch ?? base;
    // Files of this run that would stay behind.
    const leftOut = shown.files.filter((file) => file.kind === "written" && file.can_push && !values.ticked.has(file.path));
    // Only right after making it: the repo is still empty.
    const alsoBase = creating && newBranch;
    const canOpenPullRequest = !creating && !!remote?.github && login !== null && shown.has_commits && !existingPr;
    const chosen = shown.files.filter((file) => file.can_push && values.ticked.has(file.path));
    const blocked = chosen.filter((file) => file.secrets.length > 0 && !values.anyway.has(file.path));
    const missing = creating && !login
      ? "Sign in to GitHub first"
      : creating && !values.repo.trim()
        ? "Name the repo"
        : !branch
          ? "Name the branch"
          : !values.message.trim()
            ? "Write a commit message"
            : chosen.length === 0
              ? "Tick files to push"
              : blocked.length > 0
                ? "Check the files that may hold a secret"
                : null;
    const place = creating ? `${login}/${values.repo.trim()}` : (remote?.github ?? remote?.url ?? "");
    const visibility = creating
      ? values.isPrivate ? "private" : "public"
      : remote?.private === true ? "private" : remote?.private === false ? "public" : null;

    const committed = shown.files.filter(isCommitted);
    const fileRow = (file: PushFile) => (
      <li key={file.path} className="py-space-1">
        <label className="flex items-start gap-space-2">
          <input
            type="checkbox"
            aria-label={`Push ${file.path}`}
            checked={values.ticked.has(file.path)}
            disabled={!file.can_push}
            onChange={(e) =>
              change({
                ticked: toggled(values.ticked, file.path, e.target.checked),
                anyway: toggled(values.anyway, file.path, false),
              })
            }
            className={CHECK}
          />
          <span className="min-w-0">
            <span className="break-all font-mono">{file.path}</span>
            {file.kind === "report" && <span className="text-text2 dark:text-text2-dark"> (run report)</span>}
            {file.notes.map((note) => (
              <span key={note} className="block">
                {note}
              </span>
            ))}
          </span>
        </label>
        {file.secrets.length > 0 && (
          <div className="ml-[24px]">
            <p className="font-semibold text-status-failed dark:text-status-failed-dark">
              May contain a secret: {file.secrets.join(", ")}.
            </p>
            {values.ticked.has(file.path) && (
              <label className="mt-space-1 flex cursor-pointer items-start gap-space-2">
                <input
                  type="checkbox"
                  aria-label={`Push ${file.path} anyway`}
                  checked={values.anyway.has(file.path)}
                  onChange={(e) => change({ anyway: toggled(values.anyway, file.path, e.target.checked) })}
                  className={CHECK}
                />
                <span>Push anyway</span>
              </label>
            )}
          </div>
        )}
      </li>
    );

    return (
      <>
        <fieldset disabled={working}>
          <legend className="font-semibold">Where</legend>
          {shown.remotes.map((r) => (
            <label key={r.name} className="mt-space-1 flex cursor-pointer items-start gap-space-2">
              <input
                type="radio"
                name={`${id}-target`}
                checked={values.target === r.name}
                onChange={() => {
                  const nextAllow = canUseSameBranch(shown, r.name);
                  change({ target: r.name, sameBranch: nextAllow && Boolean(r.open_pr_url) });
                }}
                className={CHECK}
              />
              <span className="break-all">
                {r.name}: {r.github ?? r.url}
                {r.private !== null && (r.private ? " (private)" : " (public)")}
              </span>
            </label>
          ))}
          <label className="mt-space-1 flex cursor-pointer items-start gap-space-2">
            <input
              type="radio"
              name={`${id}-target`}
              checked={creating}
              disabled={login === null}
              onChange={() => change({ target: NEW_REPO, sameBranch: false })}
              className={CHECK}
            />
            <span>A new GitHub repo</span>
          </label>
          {problem && <p className="mt-space-1 break-words">{problem}</p>}
          {login && (
            <p className="mt-space-1 text-text2 dark:text-text2-dark">
              GitHub account: <span className="font-mono">{login}</span>
              {others > 0 && ". To use another one, run `gh auth switch` in your terminal, then reopen this panel."}
            </p>
          )}
          {creating && login && (
            <div className="mt-space-3">
              <label className="block">
                Repo name
                <input value={values.repo} onChange={(e) => change({ repo: e.target.value })} className={FIELD} />
              </label>
              <label className="mt-space-2 flex cursor-pointer items-start gap-space-2">
                <input
                  type="checkbox"
                  checked={values.isPrivate}
                  onChange={(e) => change({ isPrivate: e.target.checked })}
                  className={CHECK}
                />
                <span>Private</span>
              </label>
              {!values.isPrivate && <p className="mt-space-1 font-semibold">Anyone on the internet will be able to see it.</p>}
            </div>
          )}
          {allowSameBranch ? (
            <div className="mt-space-3" data-testid="branch-mode-picker">
              <p className="font-semibold">Branch</p>
              <label className="mt-space-1 flex cursor-pointer items-start gap-space-2">
                <input
                  type="radio"
                  name={`${id}-branch-mode`}
                  checked={useSameBranch}
                  onChange={() => change({ sameBranch: true })}
                  className={CHECK}
                />
                <span className="min-w-0 [overflow-wrap:anywhere]">
                  {remote?.open_pr_url ? (
                    <>
                      Update existing PR #{remote.open_pr_number} on{" "}
                      <span className="font-mono">{shown.branch}</span>
                      {remote.open_pr_title && (
                        <span className="block text-label text-text2 dark:text-text2-dark">
                          {remote.open_pr_title}{" "}
                          <a href={remote.open_pr_url} target="_blank" rel="noopener noreferrer" className={LINK}>
                            View PR
                          </a>
                        </span>
                      )}
                    </>
                  ) : (
                    <>
                      Push to current branch <span className="font-mono">{shown.branch}</span>
                    </>
                  )}
                </span>
              </label>
              <label className="mt-space-1 flex cursor-pointer items-start gap-space-2">
                <input
                  type="radio"
                  name={`${id}-branch-mode`}
                  checked={!useSameBranch}
                  onChange={() => change({ sameBranch: false })}
                  className={CHECK}
                />
                <span>
                  Create a new branch from <span className="font-mono">{shown.branch}</span>
                </span>
              </label>
              {!useSameBranch && (
                <label className="mt-space-2 block">
                  New branch name
                  <input value={values.branch} onChange={(e) => change({ branch: e.target.value })} className={FIELD} />
                </label>
              )}
            </div>
          ) : newBranch ? (
            <label className="mt-space-3 block">
              New branch, made from {shown.branch}
              <input value={values.branch} onChange={(e) => change({ branch: e.target.value })} className={FIELD} />
            </label>
          ) : (
            <p className="mt-space-3">
              Branch: <span className="break-all font-mono">{branch}</span>
            </p>
          )}
          {shown.has_commits && (
            <p className="mt-space-1 text-text2 dark:text-text2-dark">
              Commits already on this branch go along too, and aren&apos;t checked for secrets here.
            </p>
          )}
          <label className="mt-space-3 block">
            Commit message
            <textarea rows={4} value={values.message} onChange={(e) => change({ message: e.target.value })} className={FIELD} />
          </label>
          {canOpenPullRequest && (
            <label className="mt-space-2 flex cursor-pointer items-start gap-space-2">
              <input
                type="checkbox"
                checked={values.pullRequest}
                onChange={(e) => change({ pullRequest: e.target.checked })}
                className={CHECK}
              />
              <span>Open a pull request</span>
            </label>
          )}
        </fieldset>
        <fieldset disabled={working} className="mt-space-4">
          <legend className="font-semibold">Files</legend>
          <ul className="mt-space-1">
            {shown.files.filter((file) => !isCommitted(file)).map(fileRow)}
          </ul>
          {committed.length > 0 && (
            <details className="mt-space-2">
              <summary className={`cursor-pointer ${FOCUS}`}>{count(committed.length)} already committed</summary>
              <ul className="mt-space-1">{committed.map(fileRow)}</ul>
            </details>
          )}
        </fieldset>
        {leftOut.length > 0 && (
          <div role="note" className="mt-space-4 rounded-sm border border-status-trouble px-space-3 py-space-2">
            <p className="font-semibold">
              {leftOut.length === 1 ? "1 file from this run won't be pushed" : `${leftOut.length} files from this run won't be pushed`}
            </p>
            <ul className="mt-space-1">
              {leftOut.map((file) => (
                <li key={file.path} className="break-words">
                  <span className="break-all font-mono">{file.path}</span>
                  {file.secrets.length > 0 && ` (may contain a secret: ${file.secrets.join(", ")})`}
                </li>
              ))}
            </ul>
            <p className="mt-space-1">
              The code on GitHub may not work without {leftOut.length === 1 ? "it" : "them"}. Tick{" "}
              {leftOut.length === 1 ? "it" : "them"} above to include {leftOut.length === 1 ? "it" : "them"}.
            </p>
          </div>
        )}
        {confirming ? (
          <div role="group" aria-label="Confirm push" className="mt-space-4">
            <p className="break-words">
              {existingPr ? (
                <>
                  Commit {count(chosen.length)} and push to existing PR #{existingPr.open_pr_number} on branch {branch} of {place}
                  {visibility && ` (${visibility})`}?
                </>
              ) : (
                <>
                  Commit {count(chosen.length)} and push to branch {branch} of {place}
                  {visibility && ` (${visibility})`}
                  {values.pullRequest && canOpenPullRequest && `, then open a pull request into ${into}`}?
                </>
              )}
            </p>
            {alsoBase && <p className="mt-space-1">Your branch {base} goes too, as the new repo&apos;s main branch.</p>}
            {newBranch && <p className="mt-space-1">Your project then stays on {branch}.</p>}
            <div className="mt-space-2 flex flex-wrap gap-space-2">
              <button
                ref={confirmRef}
                type="button"
                aria-disabled={working}
                onClick={() =>
                  void send({
                    new_repo: creating ? values.repo.trim() : null,
                    private: values.isPrivate,
                    remote: creating ? null : values.target,
                    account: login,
                    on_branch: shown.branch,
                    head: shown.head,
                    branch: newBranch ? branch : null,
                    ...(useSameBranch ? { same_branch: true } : {}),
                    message: values.message,
                    files: chosen.map(({ path, hash }) => ({ path, hash, push_anyway: values.anyway.has(path) })),
                    pull_request: values.pullRequest && canOpenPullRequest,
                  })
                }
                className={PRIMARY_BUTTON}
              >
                {working ? "Pushing…" : "Yes, push"}
              </button>
              <button
                type="button"
                onClick={() => {
                  if (working) return;
                  setConfirming(false);
                  setTimeout(() => startRef.current?.focus());
                }}
                className={SECONDARY_BUTTON}
              >
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <button
            ref={startRef}
            type="button"
            aria-disabled={missing !== null}
            onClick={() => {
              if (missing !== null) return;
              setError(null);
              setConfirming(true);
            }}
            className={`mt-space-4 ${PRIMARY_BUTTON}`}
          >
            {missing ?? `Push ${count(chosen.length)}…`}
          </button>
        )}
      </>
    );
  }
}
