"use client";

import { useCallback, useMemo, useState } from "react";
import { listProjectFiles } from "@/lib/chat-api";

const FOCUS =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2";

interface CustomFilesDropdownProps {
  /** Key used to reset loaded file list when the active project changes. */
  projectPath: string | null;
  selected: string[];
  onChange: (next: string[]) => void;
  disabled?: boolean;
  /** Optional label for the dropdown summary button. */
  label?: string;
  /** Optional short helper text shown inside the dropdown. */
  description?: string;
  /** Optional toggle for automatic repo context (used in Regular Chat). */
  includeRepoContext?: boolean;
  onIncludeRepoContextChange?: (value: boolean) => void;
  /** Whether the dropdown starts expanded. */
  defaultOpen?: boolean;
  testId?: string;
}

export default function CustomFilesDropdown({
  selected,
  onChange,
  disabled = false,
  label = "Custom files",
  description = "Pick project files to always grant access to.",
  includeRepoContext,
  onIncludeRepoContextChange,
  defaultOpen = false,
  testId = "custom-files-dropdown",
}: CustomFilesDropdownProps) {
  const [open, setOpen] = useState(defaultOpen);
  const [files, setFiles] = useState<string[] | null>(null);
  const [omitted, setOmitted] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [manualPath, setManualPath] = useState("");

  const loadFiles = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listProjectFiles();
      setFiles(data.files);
      setOmitted(data.omitted);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not list project files.");
    } finally {
      setLoading(false);
    }
  }, []);

  function handleToggle() {
    const nextOpen = !open;
    setOpen(nextOpen);
    if (nextOpen && files === null && !loading) {
      void loadFiles();
    }
  }

  const selectedSet = useMemo(() => new Set(selected), [selected]);

  const filtered = useMemo(() => {
    if (!files) return [];
    const q = query.trim().toLowerCase();
    if (!q) return files.slice(0, 120);
    return files.filter((path) => path.toLowerCase().includes(q)).slice(0, 120);
  }, [files, query]);

  function togglePath(path: string) {
    if (selectedSet.has(path)) {
      onChange(selected.filter((p) => p !== path));
    } else {
      onChange([...selected, path]);
    }
  }

  function addManualPath() {
    const clean = manualPath.trim().replace(/^(\.\/)+/, "");
    if (!clean) return;
    if (!selectedSet.has(clean)) {
      onChange([...selected, clean]);
    }
    setManualPath("");
  }

  return (
    <div
      data-testid={testId}
      className="rounded-md border border-black/10 bg-surface text-small text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark"
    >
      <button
        type="button"
        aria-expanded={open}
        disabled={disabled}
        onClick={handleToggle}
        className={`flex w-full items-center justify-between gap-space-2 px-space-3 py-space-2 text-left text-small font-semibold transition-colors hover:bg-bg/60 disabled:opacity-60 dark:hover:bg-bg-dark/60 ${FOCUS}`}
      >
        <span className="flex min-w-0 items-center gap-space-2">
          <span aria-hidden className="text-label text-text2 dark:text-text2-dark">
            {open ? "▾" : "▸"}
          </span>
          <span className="truncate">{label}</span>
          {selected.length > 0 && (
            <span className="rounded-full bg-accent/15 px-[7px] py-[1px] text-[11px] font-semibold text-accent-edge">
              {selected.length}
            </span>
          )}
        </span>
        {includeRepoContext !== undefined && (
          <span className="shrink-0 text-[11px] font-normal text-text2 dark:text-text2-dark">
            {includeRepoContext ? "Auto context on" : "Manual only"}
          </span>
        )}
      </button>

      {open && (
        <div className="border-t border-black/10 px-space-3 py-space-3 dark:border-white/10">
          {includeRepoContext !== undefined && onIncludeRepoContextChange && (
            <label className="mb-space-3 flex cursor-pointer items-start gap-space-2 text-label">
              <input
                type="checkbox"
                checked={includeRepoContext}
                disabled={disabled}
                onChange={(e) => onIncludeRepoContextChange(e.target.checked)}
                className="mt-[2px] h-4 w-4 accent-accent"
              />
              <span>
                <span className="font-semibold text-text1 dark:text-text1-dark">Auto project context</span>
                <span className="block text-text2 dark:text-text2-dark">
                  Send the project file tree and key files automatically.
                </span>
              </span>
            </label>
          )}

          <p className="text-label text-text2 dark:text-text2-dark">{description}</p>

          {selected.length > 0 && (
            <div className="mt-space-2 flex flex-wrap items-center gap-[6px]">
              {selected.map((path) => (
                <span
                  key={path}
                  className="inline-flex max-w-full items-center gap-1 rounded-full border border-black/10 bg-bg px-space-2 py-[2px] font-mono text-[11px] text-text1 dark:border-white/15 dark:bg-bg-dark dark:text-text1-dark"
                >
                  <span className="truncate" title={path}>
                    {path}
                  </span>
                  <button
                    type="button"
                    disabled={disabled}
                    aria-label={`Remove ${path}`}
                    onClick={() => togglePath(path)}
                    className="ml-[2px] text-text2 hover:text-text1 dark:text-text2-dark dark:hover:text-text1-dark"
                  >
                    &times;
                  </button>
                </span>
              ))}
              <button
                type="button"
                disabled={disabled}
                onClick={() => onChange([])}
                className={`text-label text-text2 underline hover:text-text1 dark:text-text2-dark dark:hover:text-text1-dark ${FOCUS}`}
              >
                Clear
              </button>
            </div>
          )}

          <div className="mt-space-2 flex items-center gap-space-2">
            <input
              type="search"
              value={query}
              disabled={disabled}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter project files…"
              aria-label="Filter project files"
              className={`min-w-0 flex-1 rounded-sm border border-black/10 bg-bg px-space-2 py-[5px] text-label text-text1 dark:border-white/15 dark:bg-bg-dark dark:text-text1-dark ${FOCUS}`}
            />
            <button
              type="button"
              disabled={disabled || loading}
              onClick={() => void loadFiles()}
              className={`rounded-sm border border-black/10 px-space-2 py-[5px] text-label font-medium text-text2 hover:bg-bg disabled:opacity-50 dark:border-white/15 dark:text-text2-dark dark:hover:bg-bg-dark ${FOCUS}`}
            >
              {loading ? "…" : "Refresh"}
            </button>
          </div>

          {error && (
            <p role="alert" className="mt-space-2 text-label text-status-failed dark:text-status-failed-dark">
              {error}
            </p>
          )}

          {files !== null && (
            <div className="mt-space-2 max-h-[180px] overflow-y-auto rounded-sm border border-black/10 bg-bg p-space-1 dark:border-white/10 dark:bg-bg-dark">
              {filtered.length === 0 ? (
                <p className="px-space-2 py-space-2 text-label text-text2 dark:text-text2-dark">
                  {files.length === 0 ? "No project files found." : "No files match your filter."}
                </p>
              ) : (
                <ul className="flex flex-col">
                  {filtered.map((path) => {
                    const checked = selectedSet.has(path);
                    return (
                      <li key={path}>
                        <label className="flex cursor-pointer items-center gap-space-2 rounded-sm px-space-2 py-[3px] font-mono text-[11px] hover:bg-surface dark:hover:bg-surface-dark">
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={disabled}
                            onChange={() => togglePath(path)}
                            className="h-3.5 w-3.5 shrink-0 accent-accent"
                          />
                          <span className="truncate" title={path}>
                            {path}
                          </span>
                        </label>
                      </li>
                    );
                  })}
                </ul>
              )}
              {omitted > 0 && (
                <p className="px-space-2 py-space-1 text-[11px] text-text2 dark:text-text2-dark">
                  {omitted} more files not listed; add any relative path below.
                </p>
              )}
            </div>
          )}

          <div className="mt-space-2 flex items-center gap-space-2">
            <input
              type="text"
              value={manualPath}
              disabled={disabled}
              onChange={(e) => setManualPath(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addManualPath();
                }
              }}
              placeholder="Or add a relative path (e.g. docs/spec.md)"
              aria-label="Add custom file path"
              className={`min-w-0 flex-1 rounded-sm border border-black/10 bg-bg px-space-2 py-[5px] font-mono text-[11px] text-text1 dark:border-white/15 dark:bg-bg-dark dark:text-text1-dark ${FOCUS}`}
            />
            <button
              type="button"
              disabled={disabled || !manualPath.trim()}
              onClick={addManualPath}
              className={`rounded-sm border border-black/10 px-space-2 py-[5px] text-label font-semibold text-text1 hover:bg-bg disabled:opacity-50 dark:border-white/15 dark:text-text1-dark dark:hover:bg-bg-dark ${FOCUS}`}
            >
              Add
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
