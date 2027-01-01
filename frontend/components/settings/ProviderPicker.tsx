"use client";

import { useEffect, useState } from "react";

import { isAbortError } from "@/lib/api-fetch";
import {
  deleteProviderKey,
  getLLMProviders,
  saveAppSettings,
  saveProviderKey,
  testProviderConnection,
  type ProviderId,
  type ProviderInfo,
  type ProvidersStatus,
  type ProviderTestResult,
} from "@/lib/app-settings-api";

const FIELD =
  "w-full rounded-md border-[1.5px] border-black/10 bg-bg px-space-3 py-[8px] font-sans text-small text-text1 focus-visible:border-accent-edge focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 dark:border-white/10 dark:bg-bg-dark dark:text-text1-dark";

const SECONDARY_BUTTON =
  "rounded-sm border border-black/10 bg-surface px-space-3 py-space-2 text-small font-semibold text-text1 transition-colors hover:bg-bg focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 disabled:opacity-50 dark:border-white/10 dark:bg-surface-dark dark:text-text1-dark dark:hover:bg-bg-dark";

interface ProviderPickerProps {
  onSaved?: (status: ProvidersStatus) => void;
}

/** AI provider, model, API key & live connection tester backed by
 * `~/.ai-agent-wrapper/settings.json`, `~/.ai-agent-wrapper/provider-keys.json`
 * (0600), and `backend/.env`. */
export default function ProviderPicker({ onSaved }: ProviderPickerProps) {
  const [status, setStatus] = useState<ProvidersStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [provider, setProvider] = useState<ProviderId>("gemini");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKeyInput, setApiKeyInput] = useState("");

  const [saving, setSaving] = useState(false);
  const [savingKey, setSavingKey] = useState(false);
  const [testing, setTesting] = useState(false);

  const [saveMessage, setSaveMessage] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<ProviderTestResult | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    getLLMProviders(controller.signal)
      .then((data) => {
        setStatus(data);
        setProvider(data.active_provider);
        setModel(data.active_model);
        setBaseUrl(data.active_base_url ?? "");
        setLoading(false);
      })
      .catch((error: unknown) => {
        if (isAbortError(error) || controller.signal.aborted) return;
        setLoadError(error instanceof Error ? error.message : "Could not load AI providers.");
        setLoading(false);
      });
    return () => controller.abort();
  }, []);

  const selected: ProviderInfo | undefined = status?.providers.find((p) => p.id === provider);

  function handleProviderChange(nextId: ProviderId) {
    setProvider(nextId);
    setApiKeyInput("");
    setSaveMessage(null);
    setSaveError(null);
    setTestResult(null);
    const nextInfo = status?.providers.find((p) => p.id === nextId);
    if (nextInfo) {
      setModel(nextInfo.default_model);
      setBaseUrl(nextInfo.default_base_url ?? "");
    }
  }

  async function handleSaveKeyOnly() {
    const trimmed = apiKeyInput.trim();
    if (!trimmed || savingKey) return;
    setSavingKey(true);
    setSaveMessage(null);
    setSaveError(null);
    setTestResult(null);
    try {
      const fresh = await saveProviderKey(provider, trimmed);
      setStatus(fresh);
      setApiKeyInput("");
      setSaveMessage(`Saved API key for ${selected?.label ?? provider} (active immediately).`);
      onSaved?.(fresh);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : "Could not save API key.");
    } finally {
      setSavingKey(false);
    }
  }

  async function handleRemoveKey() {
    if (savingKey) return;
    setSavingKey(true);
    setSaveMessage(null);
    setSaveError(null);
    setTestResult(null);
    try {
      const fresh = await deleteProviderKey(provider);
      setStatus(fresh);
      setSaveMessage(`Removed saved key for ${selected?.label ?? provider}.`);
      onSaved?.(fresh);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : "Could not remove API key.");
    } finally {
      setSavingKey(false);
    }
  }

  async function handleSaveProvider() {
    if (saving) return;
    setSaving(true);
    setSaveMessage(null);
    setSaveError(null);
    try {
      // If the user typed a key in the box before clicking Save, save it too.
      if (apiKeyInput.trim()) {
        await saveProviderKey(provider, apiKeyInput.trim());
        setApiKeyInput("");
      }
      await saveAppSettings({
        llm_provider: provider,
        llm_model: model.trim() || null,
        llm_base_url: baseUrl.trim() || null,
      });
      const fresh = await getLLMProviders();
      setStatus(fresh);
      setProvider(fresh.active_provider);
      setModel(fresh.active_model);
      setBaseUrl(fresh.active_base_url ?? "");
      setSaveMessage(`Active: ${selected?.label ?? fresh.active_provider} (${fresh.active_model})`);
      onSaved?.(fresh);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : "Could not save AI provider.");
    } finally {
      setSaving(false);
    }
  }

  async function handleTestConnection() {
    if (testing) return;
    setTesting(true);
    setTestResult(null);
    setSaveError(null);
    try {
      const result = await testProviderConnection({
        provider,
        model: model.trim() || null,
        base_url: baseUrl.trim() || null,
        api_key: apiKeyInput.trim() || null,
      });
      setTestResult(result);
    } catch (error) {
      setTestResult({
        ok: false,
        provider,
        model: model.trim() || selected?.default_model || "",
        latency_ms: null,
        message: error instanceof Error ? error.message : "Connection test failed.",
      });
    } finally {
      setTesting(false);
    }
  }

  const showBaseUrl =
    selected?.id === "ollama" ||
    selected?.id === "openrouter" ||
    selected?.id === "openai_compatible" ||
    Boolean(baseUrl.trim());

  const keyStatusText = (() => {
    if (!selected) return "";
    if (selected.key_source === "ui") {
      return `API key saved in Settings (${selected.key_hint ?? "••••"}). Takes effect immediately.`;
    }
    if (selected.key_source === "env") {
      return `${selected.env_var} loaded from backend/.env.`;
    }
    if (!selected.requires_api_key) {
      return "Ready to use (API key optional).";
    }
    return `No API key set yet — paste one below (or set ${selected.env_var} in backend/.env).`;
  })();

  return (
    <div className="mb-space-6 border-b border-black/5 pb-space-5 dark:border-white/10" data-testid="ai-provider-section">
      <p className="mb-space-2 text-label font-bold uppercase tracking-wide text-text2 dark:text-text2-dark">
        AI provider &amp; model
      </p>
      <p className="mb-space-3 text-small leading-relaxed text-text2 dark:text-text2-dark">
        Choose which AI provider and model powers planning and agent runs. Keys saved here are stored privately on this
        computer (<code className="font-mono text-[0.9em]">0600</code>) and take effect immediately — no restart needed.
      </p>

      {loading && <p className="text-small text-text2 dark:text-text2-dark">Loading providers…</p>}
      {loadError && (
        <p role="alert" className="text-small text-status-failed dark:text-status-failed-dark">
          {loadError}
        </p>
      )}

      {!loading && status && (
        <div className="flex flex-col gap-space-3">
          <div>
            <label
              htmlFor="llm-provider-select"
              className="mb-space-1 block text-label font-semibold text-text1 dark:text-text1-dark"
            >
              Provider
            </label>
            <select
              id="llm-provider-select"
              value={provider}
              onChange={(event) => handleProviderChange(event.target.value as ProviderId)}
              className={FIELD}
            >
              {status.providers.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                  {item.requires_api_key ? (item.configured ? " (ready)" : " (key needed)") : " (no key needed)"}
                </option>
              ))}
            </select>
            {selected && (
              <div className="mt-space-1 flex flex-wrap items-center justify-between gap-space-2">
                <p className="flex items-center gap-[6px] text-label text-text2 dark:text-text2-dark">
                  <span
                    aria-hidden
                    className={`inline-block h-[7px] w-[7px] flex-shrink-0 rounded-full ${
                      selected.configured ? "bg-status-completed" : "bg-status-waiting-input"
                    }`}
                  />
                  <span>{keyStatusText}</span>
                </p>
                {selected.key_source === "ui" && (
                  <button
                    type="button"
                    disabled={savingKey}
                    onClick={() => void handleRemoveKey()}
                    className="text-label font-semibold text-status-failed underline hover:opacity-80 disabled:opacity-50 dark:text-status-failed-dark"
                  >
                    Remove key
                  </button>
                )}
              </div>
            )}
          </div>

          {selected && (selected.requires_api_key || selected.env_var) && (
            <div>
              <label
                htmlFor="llm-api-key-input"
                className="mb-space-1 block text-label font-semibold text-text1 dark:text-text1-dark"
              >
                API key {selected.requires_api_key ? "" : "(optional)"}
              </label>
              <div className="flex gap-space-2">
                <input
                  id="llm-api-key-input"
                  type="password"
                  autoComplete="off"
                  value={apiKeyInput}
                  onChange={(event) => {
                    setApiKeyInput(event.target.value);
                    setTestResult(null);
                  }}
                  placeholder={
                    selected.configured
                      ? `Paste a new ${selected.label} key to replace`
                      : `Paste your ${selected.label} API key`
                  }
                  className={`${FIELD} font-mono`}
                />
                <button
                  type="button"
                  disabled={!apiKeyInput.trim() || savingKey}
                  onClick={() => void handleSaveKeyOnly()}
                  className={`flex-shrink-0 ${SECONDARY_BUTTON}`}
                >
                  {savingKey ? "Saving…" : "Save key"}
                </button>
              </div>
            </div>
          )}

          <div>
            <label
              htmlFor="llm-model-input"
              className="mb-space-1 block text-label font-semibold text-text1 dark:text-text1-dark"
            >
              Default model
            </label>
            <input
              id="llm-model-input"
              type="text"
              value={model}
              onChange={(event) => {
                setModel(event.target.value);
                setSaveMessage(null);
                setTestResult(null);
              }}
              placeholder={selected?.default_model || "Enter a model ID"}
              className={`${FIELD} font-mono`}
            />
            {selected && selected.suggested_models.length > 0 && (
              <div className="mt-space-2 flex flex-wrap gap-[6px]">
                {selected.suggested_models.map((opt) => {
                  const active = model.trim() === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setModel(opt.id);
                        setSaveMessage(null);
                        setTestResult(null);
                      }}
                      className={`rounded-full border px-[10px] py-[3px] text-[12px] font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 ${
                        active
                          ? "border-accent bg-accent/15 text-text1 dark:text-text1-dark"
                          : "border-black/10 bg-surface text-text2 hover:text-text1 dark:border-white/10 dark:bg-surface-dark dark:text-text2-dark dark:hover:text-text1-dark"
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {showBaseUrl && (
            <div>
              <label
                htmlFor="llm-base-url-input"
                className="mb-space-1 block text-label font-semibold text-text1 dark:text-text1-dark"
              >
                Base URL {selected?.id === "openai_compatible" ? "(required)" : "(optional)"}
              </label>
              <input
                id="llm-base-url-input"
                type="url"
                value={baseUrl}
                onChange={(event) => {
                  setBaseUrl(event.target.value);
                  setSaveMessage(null);
                  setTestResult(null);
                }}
                placeholder={selected?.default_base_url ?? "https://api.example.com/v1"}
                className={`${FIELD} font-mono`}
              />
            </div>
          )}

          <div className="flex flex-wrap items-center gap-space-2">
            <button
              type="button"
              onClick={() => void handleSaveProvider()}
              disabled={saving}
              className="rounded-sm bg-accent px-space-4 py-space-2 text-small font-semibold text-on-accent shadow-[inset_0_0_0_1px_var(--theme-accent-rim),0_2px_8px_rgba(var(--theme-glow),.28)] transition-transform active:scale-[0.98] focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 disabled:opacity-50"
            >
              {saving ? "Saving…" : "Save AI provider"}
            </button>
            <button
              type="button"
              onClick={() => void handleTestConnection()}
              disabled={testing}
              className={SECONDARY_BUTTON}
            >
              {testing ? "Testing…" : "Test connection"}
            </button>
          </div>

          {saveMessage && (
            <p role="status" className="text-label text-status-completed dark:text-status-completed-dark">
              {saveMessage}
            </p>
          )}
          {saveError && (
            <p role="alert" className="text-small text-status-failed dark:text-status-failed-dark">
              {saveError}
            </p>
          )}
          {testResult && (
            <p
              role={testResult.ok ? "status" : "alert"}
              data-testid="provider-test-result"
              className={`rounded-sm border px-space-3 py-space-2 text-label ${
                testResult.ok
                  ? "border-status-completed/30 bg-status-completed/10 text-status-completed dark:text-status-completed-dark"
                  : "border-status-failed/30 bg-status-failed/10 text-status-failed dark:text-status-failed-dark"
              }`}
            >
              {testResult.message}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
