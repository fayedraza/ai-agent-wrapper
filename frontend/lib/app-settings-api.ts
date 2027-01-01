/**
 * Client for the app's own settings (Story 4.3a), kept by the backend in
 * `~/.ai-agent-wrapper/settings.json`, plus AI provider metadata, API key
 * management, and live connection testing under `/api/llm/providers`.
 */

import { apiFetch } from "@/lib/api-fetch";
import { readErrorMessage } from "@/lib/settings-api";

export type ProviderId =
  | "gemini"
  | "anthropic"
  | "openai"
  | "openrouter"
  | "ollama"
  | "openai_compatible";

export type KeySource = "ui" | "env" | "none";

export interface AppSettings {
  /** Search the public MCP Registry when none of your servers fits. On by default. */
  registry_search: boolean;
  /** Story 4.4: build a custom MCP server (FastMCP, from a tool spec) when a
   * service has no official one. On by default. */
  build_custom_servers: boolean;
  /** Selected AI provider override, or null to auto-detect from keys/env. */
  llm_provider?: ProviderId | null;
  /** Selected model override, or null for the provider's default model. */
  llm_model?: string | null;
  /** Optional custom API base URL (e.g. Ollama, OpenRouter, or proxy). */
  llm_base_url?: string | null;
}

export interface ModelOption {
  id: string;
  label: string;
}

export interface ProviderInfo {
  id: ProviderId;
  label: string;
  env_var: string | null;
  alt_env_vars: string[];
  configured: boolean;
  key_source: KeySource;
  key_hint: string | null;
  requires_api_key: boolean;
  default_model: string;
  default_base_url: string | null;
  supports_base_url: boolean;
  suggested_models: ModelOption[];
}

export interface ProvidersStatus {
  active_provider: ProviderId;
  active_model: string;
  active_base_url: string | null;
  model_source: string;
  providers: ProviderInfo[];
}

export interface ProviderTestResult {
  ok: boolean;
  provider: ProviderId;
  model: string;
  latency_ms: number | null;
  message: string;
}

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export async function getAppSettings(signal?: AbortSignal): Promise<AppSettings> {
  const response = await apiFetch(`${API_BASE_URL}/api/app-settings`, {}, { signal });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Loading settings failed (${response.status}).`));
  return (await response.json()) as AppSettings;
}

export async function saveAppSettings(settings: Partial<AppSettings>): Promise<AppSettings> {
  const response = await apiFetch(`${API_BASE_URL}/api/app-settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Saving settings failed (${response.status}).`));
  return (await response.json()) as AppSettings;
}

export async function getLLMProviders(signal?: AbortSignal): Promise<ProvidersStatus> {
  const response = await apiFetch(`${API_BASE_URL}/api/llm/providers`, {}, { signal });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Loading AI providers failed (${response.status}).`));
  return (await response.json()) as ProvidersStatus;
}

export async function saveProviderKey(provider: ProviderId, apiKey: string): Promise<ProvidersStatus> {
  const response = await apiFetch(`${API_BASE_URL}/api/llm/providers/${encodeURIComponent(provider)}/key`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: apiKey }),
  });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Saving API key failed (${response.status}).`));
  return (await response.json()) as ProvidersStatus;
}

export async function deleteProviderKey(provider: ProviderId): Promise<ProvidersStatus> {
  const response = await apiFetch(`${API_BASE_URL}/api/llm/providers/${encodeURIComponent(provider)}/key`, {
    method: "DELETE",
  });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Removing API key failed (${response.status}).`));
  return (await response.json()) as ProvidersStatus;
}

export async function testProviderConnection(payload: {
  provider: ProviderId;
  model?: string | null;
  base_url?: string | null;
  api_key?: string | null;
}): Promise<ProviderTestResult> {
  const response = await apiFetch(`${API_BASE_URL}/api/llm/providers/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(await readErrorMessage(response, `Connection test failed (${response.status}).`));
  return (await response.json()) as ProviderTestResult;
}
