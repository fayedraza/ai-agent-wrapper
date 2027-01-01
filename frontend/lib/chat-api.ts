/** Client helpers for Regular Chat mode and selectable project files. */

import { apiFetch } from "./api-fetch";
import type { ProposedFile, PushPreview, PushRequest } from "./runs-api";
import { readErrorMessage } from "./settings-api";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export interface ProjectFilesResponse {
  project_root: string;
  files: string[];
  omitted: number;
}

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface ChatRequestPayload {
  messages: ChatTurn[];
  include_repo_context: boolean;
  custom_files: string[];
}

export interface ChatReviewResponse {
  project_root: string;
  display_text: string;
  files: ProposedFile[];
  new_top_level_dirs: string[];
}

export interface ChatApplyFile {
  path: string;
  content: string;
  disk_hash: string | null;
}

export interface ChatApplyResult {
  project_root: string;
  written: string[];
}

export type ChatStreamEvent =
  | { type: "meta"; provider: string; model: string; custom_files: string[] }
  | { type: "delta"; text: string }
  | {
      type: "done";
      full_text: string;
      display_text: string;
      files: ProposedFile[];
      new_top_level_dirs: string[];
      input_tokens: number;
      output_tokens: number;
    }
  | { type: "error"; message: string };

export async function listProjectFiles(signal?: AbortSignal): Promise<ProjectFilesResponse> {
  const response = await apiFetch(`${API_BASE_URL}/api/projects/files`, { method: "GET" }, { signal, mutates: false });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Loading project files failed (${response.status}).`));
  }
  return (await response.json()) as ProjectFilesResponse;
}

export async function reviewChatFiles(replyText: string, signal?: AbortSignal): Promise<ChatReviewResponse> {
  const response = await apiFetch(
    `${API_BASE_URL}/api/chat/review`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reply_text: replyText }),
    },
    { signal, mutates: false }
  );
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Reviewing proposed files failed (${response.status}).`));
  }
  return (await response.json()) as ChatReviewResponse;
}

export async function applyChatFiles(files: ChatApplyFile[]): Promise<ChatApplyResult> {
  const response = await apiFetch(`${API_BASE_URL}/api/chat/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ files }),
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Writing files failed (${response.status}).`));
  }
  return (await response.json()) as ChatApplyResult;
}

export async function previewChatPush(
  files: string[],
  task: string,
  signal?: AbortSignal
): Promise<PushPreview> {
  const response = await apiFetch(
    `${API_BASE_URL}/api/chat/push/preview`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ files, task }),
    },
    { signal, mutates: false, timeoutMs: 60_000 }
  );
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Checking GitHub push failed (${response.status}).`));
  }
  return (await response.json()) as PushPreview;
}

export async function pushChatFiles(
  chatFiles: string[],
  request: PushRequest,
  task = ""
): Promise<PushPreview> {
  const response = await apiFetch(
    `${API_BASE_URL}/api/chat/push`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...request, chat_files: chatFiles, task }),
    },
    { timeoutMs: 360_000 }
  );
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Pushing files failed (${response.status}).`));
  }
  return (await response.json()) as PushPreview;
}

export async function streamChat(
  payload: ChatRequestPayload,
  options: {
    onEvent: (event: ChatStreamEvent) => void;
    signal?: AbortSignal;
  }
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: options.signal,
  });

  if (!response.ok) {
    throw new Error(await readErrorMessage(response, `Chat request failed (${response.status}).`));
  }
  if (!response.body) {
    throw new Error("The chat stream ended before sending any data.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const flushBlock = (block: string) => {
    const dataLines = block
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart());
    if (dataLines.length === 0) return;
    const raw = dataLines.join("\n");
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw) as ChatStreamEvent;
      options.onEvent(parsed);
    } catch {
      // Ignore partial or non-JSON keepalive frames.
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? "";
      for (const part of parts) {
        flushBlock(part);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      flushBlock(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}
