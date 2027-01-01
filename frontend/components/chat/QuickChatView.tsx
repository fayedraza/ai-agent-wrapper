"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import CustomFilesDropdown from "@/components/CustomFilesDropdown";
import LineCounts from "@/components/run/LineCounts";
import Markdown from "@/components/run/Markdown";
import PushPanel from "@/components/run/PushPanel";
import { PRIMARY_BUTTON, SECONDARY_BUTTON } from "@/components/run/buttons";
import type { ProvidersStatus } from "@/lib/app-settings-api";
import {
  applyChatFiles,
  previewChatPush,
  pushChatFiles,
  reviewChatFiles,
  streamChat,
  type ChatTurn,
} from "@/lib/chat-api";
import type { ProposedFile } from "@/lib/runs-api";

const FOCUS =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2";

const STATE_LABELS: Record<ProposedFile["state"], string> = {
  new: "New file",
  changed: "Changes an existing file",
  same: "Already in the project",
  incomplete: "Incomplete",
  refused: "Can't be written",
};

interface DisplayMessage {
  id: string;
  role: "user" | "assistant";
  /** Full text sent back in multi-turn history (including @@file blocks for context). */
  rawContent: string;
  /** Clean text shown in the chat bubble (without bulky raw @@file walls). */
  displayContent: string;
  proposedCount?: number;
  model?: string;
}

interface QuickChatViewProps {
  projectPath: string | null;
  projectName: string | null;
  providerStatus: ProvidersStatus | null;
  customFiles: string[];
  onCustomFilesChange: (next: string[]) => void;
}

function fileCountLabel(n: number): string {
  return n === 1 ? "1 file" : `${n} files`;
}

export default function QuickChatView({
  projectPath,
  projectName,
  providerStatus,
  customFiles,
  onCustomFilesChange,
}: QuickChatViewProps) {
  const [messages, setMessages] = useState<DisplayMessage[]>([]);
  const [draftInput, setDraftInput] = useState("");
  const [includeRepoContext, setIncludeRepoContext] = useState(true);
  const [streaming, setStreaming] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [chatError, setChatError] = useState<string | null>(null);

  // Right-side proposed files review state (latest reply that proposed files).
  const [latestProposalRaw, setLatestProposalRaw] = useState<string | null>(null);
  const [proposedFiles, setProposedFiles] = useState<ProposedFile[]>([]);
  const [newTopLevelDirs, setNewTopLevelDirs] = useState<string[]>([]);
  const [ticked, setTicked] = useState<Set<string>>(() => new Set());
  const [confirmingWrite, setConfirmingWrite] = useState(false);
  const [writing, setWriting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [writeError, setWriteError] = useState<string | null>(null);
  const [writeSuccess, setWriteSuccess] = useState<string | null>(null);
  const [writtenPaths, setWrittenPaths] = useState<string[]>([]);
  const [lastTask, setLastTask] = useState("");

  const abortRef = useRef<AbortController | null>(null);
  const feedEndRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

  // Abort any in-flight chat stream on unmount (project switches remount via `key`).
  useEffect(() => () => abortRef.current?.abort(), []);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, streamingText]);

  const applyProposedFilesState = useCallback(
    (files: ProposedFile[], newDirs: string[], options?: { replace?: boolean }) => {
      if (options?.replace) {
        setProposedFiles(files);
        setNewTopLevelDirs(newDirs);
        setTicked(new Set(files.filter((f) => f.can_apply && f.ticked).map((f) => f.path)));
      } else {
        // Merge new proposals into the right-side list by path so asking for
        // follow-up files in another turn doesn't wipe earlier un-written files.
        setProposedFiles((prev) => {
          const byPath = new Map(prev.map((f) => [f.path.toLowerCase(), f]));
          for (const incoming of files) {
            byPath.set(incoming.path.toLowerCase(), incoming);
          }
          return Array.from(byPath.values());
        });
        setNewTopLevelDirs((prev) => Array.from(new Set([...prev, ...newDirs])));
        setTicked((prev) => {
          const next = new Set(prev);
          for (const incoming of files) {
            if (incoming.can_apply && incoming.ticked) next.add(incoming.path);
            else if (!incoming.can_apply) next.delete(incoming.path);
          }
          return next;
        });
      }
      setConfirmingWrite(false);
      setWriteError(null);
    },
    []
  );

  const refreshDiffs = useCallback(
    async (rawText: string) => {
      setRefreshing(true);
      setWriteError(null);
      try {
        const review = await reviewChatFiles(rawText);
        applyProposedFilesState(review.files, review.new_top_level_dirs, { replace: true });
      } catch (err) {
        setWriteError(err instanceof Error ? err.message : "Could not refresh file diffs.");
      } finally {
        setRefreshing(false);
      }
    },
    [applyProposedFilesState]
  );

  async function handleSend() {
    const trimmed = draftInput.trim();
    if (!trimmed || streaming) return;

    setChatError(null);
    setWriteSuccess(null);
    setLastTask(trimmed);
    const userMsg: DisplayMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      rawContent: trimmed,
      displayContent: trimmed,
    };
    const nextHistory = [...messages, userMsg];
    setMessages(nextHistory);
    setDraftInput("");
    setStreaming(true);
    setStreamingText("");

    const controller = new AbortController();
    abortRef.current = controller;

    const wireMessages: ChatTurn[] = nextHistory.map((m) => ({
      role: m.role,
      content: m.rawContent,
    }));

    let accumulated = "";
    let activeModel = providerStatus?.active_model;
    let receivedDone = false;

    try {
      await streamChat(
        {
          messages: wireMessages,
          include_repo_context: includeRepoContext,
          custom_files: customFiles,
        },
        {
          signal: controller.signal,
          onEvent: (event) => {
            if (event.type === "meta") {
              activeModel = event.model;
            } else if (event.type === "delta") {
              accumulated += event.text;
              setStreamingText(accumulated);
            } else if (event.type === "error") {
              setChatError(event.message);
            } else if (event.type === "done") {
              receivedDone = true;
              const full = event.full_text || accumulated;
              const display = event.display_text || full;
              const assistantMsg: DisplayMessage = {
                id: `a-${Date.now()}`,
                role: "assistant",
                rawContent: full,
                displayContent: display,
                proposedCount: event.files.length,
                model: activeModel,
              };
              setMessages((prev) => [...prev, assistantMsg]);
              if (event.files.length > 0) {
                setLatestProposalRaw((prev) => (prev ? `${prev}\n\n${full}` : full));
                applyProposedFilesState(event.files, event.new_top_level_dirs);
              }
            }
          },
        }
      );

      if (!receivedDone && accumulated.trim() && !controller.signal.aborted) {
        setMessages((prev) => [
          ...prev,
          {
            id: `a-${Date.now()}`,
            role: "assistant",
            rawContent: accumulated,
            displayContent: accumulated,
            model: activeModel,
          },
        ]);
      }
    } catch (err) {
      if (controller.signal.aborted) {
        if (accumulated.trim()) {
          setMessages((prev) => [
            ...prev,
            {
              id: `a-${Date.now()}`,
              role: "assistant",
              rawContent: accumulated,
              displayContent: `${accumulated}\n\n*(Stopped)*`,
              model: activeModel,
            },
          ]);
        }
      } else {
        setChatError(err instanceof Error ? err.message : "Chat request failed.");
      }
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      setStreaming(false);
      setStreamingText("");
      composerRef.current?.focus();
    }
  }

  function handleStop() {
    abortRef.current?.abort();
  }

  function handleNewChat() {
    abortRef.current?.abort();
    setMessages([]);
    setStreaming(false);
    setStreamingText("");
    setChatError(null);
    setLatestProposalRaw(null);
    setProposedFiles([]);
    setNewTopLevelDirs([]);
    setTicked(new Set());
    setConfirmingWrite(false);
    setWriteError(null);
    setWriteSuccess(null);
    setWrittenPaths([]);
    setLastTask("");
    composerRef.current?.focus();
  }

  function toggleFile(path: string) {
    setConfirmingWrite(false);
    setWriteError(null);
    setTicked((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  const chosenFiles = useMemo(
    () => proposedFiles.filter((f) => f.can_apply && ticked.has(f.path)),
    [proposedFiles, ticked]
  );
  const replacedCount = useMemo(() => chosenFiles.filter((f) => f.state === "changed").length, [chosenFiles]);
  const newTopDirSet = useMemo(() => new Set(newTopLevelDirs.map((d) => d.toLowerCase())), [newTopLevelDirs]);

  async function handleConfirmWrite() {
    if (writing || chosenFiles.length === 0) return;
    setWriting(true);
    setWriteError(null);
    setWriteSuccess(null);
    try {
      const result = await applyChatFiles(
        chosenFiles.map((f) => ({
          path: f.path,
          content: f.content,
          disk_hash: f.disk_hash,
        }))
      );
      setWriteSuccess(`Wrote ${fileCountLabel(result.written.length)} to ${projectName || "your project"}.`);
      setWrittenPaths((prev) => Array.from(new Set([...prev, ...result.written])));
      setConfirmingWrite(false);
      if (latestProposalRaw) {
        await refreshDiffs(latestProposalRaw);
      }
    } catch (err) {
      setWriteError(err instanceof Error ? err.message : "Could not write the files.");
      setConfirmingWrite(false);
    } finally {
      setWriting(false);
    }
  }

  const activeProviderLabel =
    providerStatus?.providers.find((p) => p.id === providerStatus.active_provider)?.label ??
    providerStatus?.active_provider;

  return (
    <div
      data-testid="quick-chat-view"
      className="grid w-full grid-cols-1 items-start gap-space-5 lg:grid-cols-[minmax(0,1fr)_390px]"
    >
      {/* Left column: multi-turn streaming chat */}
      <section
        aria-label="Regular chat"
        className="flex min-w-0 flex-col rounded-md border border-black/10 bg-surface dark:border-white/10 dark:bg-surface-dark"
      >
        <div className="flex flex-wrap items-center justify-between gap-space-2 border-b border-black/10 px-space-4 py-space-3 dark:border-white/10">
          <div className="min-w-0">
            <h1 className="text-body font-bold text-text1 dark:text-text1-dark">Regular chat</h1>
            <p className="text-label text-text2 dark:text-text2-dark">
              Chat directly with {activeProviderLabel ? `${activeProviderLabel} (${providerStatus?.active_model})` : "your AI model"} for quick questions and targeted edits.
            </p>
          </div>
          {messages.length > 0 && (
            <button
              type="button"
              onClick={handleNewChat}
              className={SECONDARY_BUTTON}
            >
              New chat
            </button>
          )}
        </div>

        <div
          data-testid="chat-messages"
          className="flex min-h-[340px] max-h-[60vh] flex-col gap-space-3 overflow-y-auto px-space-4 py-space-4"
        >
          {messages.length === 0 && !streaming && (
            <div className="my-auto py-space-5 text-center">
              <p className="text-small font-semibold text-text1 dark:text-text1-dark">
                Ask anything or request a quick edit
              </p>
              <p className="mx-auto mt-space-1 max-w-md text-label leading-relaxed text-text2 dark:text-text2-dark">
                File edits proposed in chat appear in the right-side review panel with diffs before anything is written
                to your project. Use the dropdown on the right to attach custom files.
              </p>
            </div>
          )}

          {messages.map((msg) => (
            <div
              key={msg.id}
              data-testid={msg.role === "user" ? "chat-message-user" : "chat-message-assistant"}
              className={`min-w-0 rounded-md px-space-4 py-space-3 text-small ${
                msg.role === "user"
                  ? "ml-auto max-w-[88%] border border-accent-edge/30 bg-accent/10 text-text1 dark:text-text1-dark"
                  : "w-full border border-black/10 bg-bg text-text1 dark:border-white/10 dark:bg-bg-dark dark:text-text1-dark"
              }`}
            >
              <div className="mb-space-1 flex items-center justify-between gap-space-2 text-[11px] font-semibold uppercase tracking-wide text-text2 dark:text-text2-dark">
                <span>{msg.role === "user" ? "You" : msg.model || "Assistant"}</span>
                {msg.proposedCount ? (
                  <span className="rounded-full border border-accent-edge/40 bg-accent/10 px-[7px] py-[1px] font-sans normal-case text-accent-edge">
                    {fileCountLabel(msg.proposedCount)} proposed →
                  </span>
                ) : null}
              </div>
              {msg.role === "user" ? (
                <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{msg.displayContent}</p>
              ) : (
                <div className="[overflow-wrap:anywhere]">
                  <Markdown text={msg.displayContent} />
                </div>
              )}
            </div>
          ))}

          {streaming && (
            <div
              data-testid="chat-message-streaming"
              className="w-full min-w-0 rounded-md border border-black/10 bg-bg px-space-4 py-space-3 text-small text-text1 dark:border-white/10 dark:bg-bg-dark dark:text-text1-dark"
            >
              <div className="mb-space-1 flex items-center gap-space-2 text-[11px] font-semibold uppercase tracking-wide text-text2 dark:text-text2-dark">
                <span>{providerStatus?.active_model || "Assistant"}</span>
                <span className="font-normal normal-case">Thinking…</span>
              </div>
              {streamingText ? (
                <div className="[overflow-wrap:anywhere]">
                  <Markdown text={streamingText} />
                </div>
              ) : (
                <p className="text-label text-text2 dark:text-text2-dark">Waiting for response…</p>
              )}
            </div>
          )}

          <div ref={feedEndRef} />
        </div>

        {chatError && (
          <p
            role="alert"
            className="mx-space-4 mb-space-2 rounded-sm border border-status-failed/30 bg-status-failed/10 px-space-3 py-space-2 text-label text-status-failed dark:text-status-failed-dark"
          >
            {chatError}
          </p>
        )}

        <div className="border-t border-black/10 p-space-3 dark:border-white/10">
          <label htmlFor="quick-chat-input" className="sr-only">
            Message your AI model
          </label>
          <textarea
            ref={composerRef}
            id="quick-chat-input"
            value={draftInput}
            onChange={(e) => setDraftInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
            rows={3}
            disabled={streaming}
            placeholder="Ask a question or describe a quick change… (Enter to send, Shift+Enter for new line)"
            className={`w-full resize-y rounded-sm border-[1.5px] border-black/10 bg-bg px-space-3 py-space-2 font-sans text-small text-text1 disabled:opacity-60 dark:border-white/10 dark:bg-bg-dark dark:text-text1-dark ${FOCUS}`}
          />
          <div className="mt-space-2 flex flex-wrap items-center justify-between gap-space-2">
            <span className="text-label text-text2 dark:text-text2-dark">
              {includeRepoContext ? "Project context on" : "Project context off"}
              {customFiles.length > 0 ? ` · ${customFiles.length} custom file${customFiles.length === 1 ? "" : "s"}` : ""}
            </span>
            <div className="flex items-center gap-space-2">
              {streaming ? (
                <button type="button" onClick={handleStop} className={SECONDARY_BUTTON}>
                  Stop
                </button>
              ) : (
                <button
                  type="button"
                  disabled={!draftInput.trim()}
                  onClick={() => void handleSend()}
                  className={PRIMARY_BUTTON}
                >
                  Send
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* Right column: Context & Custom Files dropdown + Proposed File Changes review */}
      <aside aria-label="Chat context and proposed files" className="flex min-w-0 flex-col gap-space-4">
        <CustomFilesDropdown
          key={projectPath ?? "none"}
          projectPath={projectPath}
          selected={customFiles}
          onChange={onCustomFilesChange}
          disabled={streaming}
          label="Context & custom files"
          description="Select specific files to include in every message, even if Auto project context is off."
          includeRepoContext={includeRepoContext}
          onIncludeRepoContextChange={setIncludeRepoContext}
          testId="chat-context-dropdown"
        />

        <section
          aria-label="Proposed file changes"
          data-testid="chat-files-panel"
          className="rounded-md border border-black/10 bg-surface px-space-4 py-space-4 text-small text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark"
        >
          <div className="flex items-center justify-between gap-space-2">
            <h2 className="font-semibold">
              Proposed changes{proposedFiles.length > 0 ? ` (${proposedFiles.length})` : ""}
            </h2>
            {latestProposalRaw && (
              <button
                type="button"
                disabled={refreshing || writing}
                onClick={() => void refreshDiffs(latestProposalRaw)}
                className={`text-label font-medium text-text2 underline hover:text-text1 disabled:opacity-50 dark:text-text2-dark dark:hover:text-text1-dark ${FOCUS}`}
              >
                {refreshing ? "Refreshing…" : "Refresh diffs"}
              </button>
            )}
          </div>

          {proposedFiles.length === 0 ? (
            <p className="mt-space-2 text-label leading-relaxed text-text2 dark:text-text2-dark">
              No file changes proposed yet. Ask the AI to edit or create a file and its diff will show up here for
              review before writing.
            </p>
          ) : (
            <>
              {newTopLevelDirs.length > 0 && (
                <div
                  role="note"
                  className="mt-space-3 rounded-sm border border-status-waiting-input/40 bg-status-waiting-input/10 px-space-3 py-space-2 text-label text-text1 dark:text-text1-dark"
                >
                  <p className="font-semibold">
                    Creates {newTopLevelDirs.length === 1 ? "a new top-level folder" : "new top-level folders"}:{" "}
                    {newTopLevelDirs.map((dir, i) => (
                      <span key={dir}>
                        {i > 0 && ", "}
                        <code className="font-mono">{dir}/</code>
                      </span>
                    ))}
                  </p>
                  <p className="mt-[2px] text-text2 dark:text-text2-dark">
                    Double-check that these belong in a new folder instead of an existing package.
                  </p>
                </div>
              )}

              <ul className="mt-space-3 flex flex-col gap-space-3">
                {proposedFiles.map((file) => {
                  const isNewTopDir =
                    file.can_apply &&
                    file.state === "new" &&
                    file.path.includes("/") &&
                    newTopDirSet.has(file.path.split("/", 1)[0].toLowerCase());
                  return (
                    <li
                      key={file.path}
                      className="rounded-sm border border-black/10 bg-bg p-space-3 dark:border-white/10 dark:bg-bg-dark"
                    >
                      <label className="flex items-start gap-space-2">
                        <input
                          type="checkbox"
                          checked={file.can_apply && ticked.has(file.path)}
                          disabled={!file.can_apply || writing}
                          onChange={() => toggleFile(file.path)}
                          className={`mt-[3px] h-4 w-4 shrink-0 accent-accent ${FOCUS}`}
                        />
                        <span className="min-w-0 flex-1">
                          <span className="break-all font-mono text-label font-medium">{file.path}</span>{" "}
                          <LineCounts added={file.added} removed={file.removed} />
                          {isNewTopDir && (
                            <span className="ml-space-1 inline-block rounded-full border border-status-waiting-input/50 bg-status-waiting-input/15 px-[6px] py-[1px] text-[10px] font-semibold text-[#8A5A0F] dark:text-status-waiting-input-dark">
                              New top-level folder
                            </span>
                          )}
                          <span className="block text-[11px] text-text2 dark:text-text2-dark">
                            {STATE_LABELS[file.state]}
                          </span>
                          {file.replaced_because && (
                            <span className="mt-[2px] block text-[11px] text-text2 [overflow-wrap:anywhere] dark:text-text2-dark">
                              {file.replaced_because}
                            </span>
                          )}
                        </span>
                      </label>

                      {file.notes.length > 0 && (
                        <ul className="mt-space-2 flex flex-col gap-1 pl-6 text-[11px] text-status-failed dark:text-status-failed-dark">
                          {file.notes.map((note) => (
                            <li key={note}>{note}</li>
                          ))}
                        </ul>
                      )}

                      {file.can_apply && (
                        <details className="mt-space-2 pl-6 text-label">
                          <summary className={`cursor-pointer font-medium text-text2 hover:text-text1 dark:text-text2-dark dark:hover:text-text1-dark ${FOCUS}`}>
                            {file.diff !== null ? "Show diff" : "Show content"}
                          </summary>
                          <pre
                            tabIndex={0}
                            className={`mt-space-2 max-h-[260px] overflow-auto rounded-sm border border-black/10 p-space-2 font-mono text-[11px] dark:border-white/10 ${FOCUS}`}
                          >
                            {file.diff ?? file.content}
                          </pre>
                        </details>
                      )}
                    </li>
                  );
                })}
              </ul>

              {writeError && (
                <p role="alert" className="mt-space-3 text-label text-status-failed dark:text-status-failed-dark">
                  {writeError}
                </p>
              )}

              {writeSuccess && (
                <p role="status" className="mt-space-3 text-label font-medium text-status-completed dark:text-status-completed-dark">
                  {writeSuccess}
                </p>
              )}

              <div className="mt-space-4">
                {confirmingWrite ? (
                  <div role="group" aria-label="Confirm writing chat files">
                    <p className="text-label">
                      Write {fileCountLabel(chosenFiles.length)} to{" "}
                      <span className="font-semibold">{projectName || "this project"}</span>
                      {replacedCount > 0 &&
                        `, replacing ${replacedCount} existing ${replacedCount === 1 ? "file" : "files"}`}
                      ?
                    </p>
                    <div className="mt-space-2 flex flex-wrap gap-space-2">
                      <button
                        type="button"
                        disabled={writing}
                        onClick={() => void handleConfirmWrite()}
                        className={PRIMARY_BUTTON}
                      >
                        {writing ? "Writing…" : "Yes, write"}
                      </button>
                      <button
                        type="button"
                        disabled={writing}
                        onClick={() => setConfirmingWrite(false)}
                        className={SECONDARY_BUTTON}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <button
                    type="button"
                    disabled={chosenFiles.length === 0 || writing}
                    onClick={() => {
                      setWriteError(null);
                      setConfirmingWrite(true);
                    }}
                    className={PRIMARY_BUTTON}
                  >
                    {chosenFiles.length === 0
                      ? "Tick files to write"
                      : `Write ${fileCountLabel(chosenFiles.length)}…`}
                  </button>
                )}
              </div>
            </>
          )}
        </section>

        <div
          data-testid="chat-push-container"
          className="flex flex-wrap items-start gap-space-2"
        >
          <PushPanel
            key={writtenPaths.join("|") || "uncommitted"}
            runId="quick-chat"
            loadPreview={(signal) => previewChatPush(writtenPaths, lastTask, signal)}
            submitPush={(request) => pushChatFiles(writtenPaths, request, lastTask)}
          />
        </div>
      </aside>
    </div>
  );
}
