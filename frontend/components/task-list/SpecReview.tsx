"use client";

import { useId, useState, type ReactNode } from "react";

import type { SpecCapability, SpecQuestion, TaskSpec } from "@/lib/meta-planner-api";

const FIELD =
  "w-full rounded-sm border border-black/10 bg-bg px-space-2 py-space-2 font-sans text-small text-text1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 disabled:opacity-60 dark:border-white/10 dark:bg-bg-dark dark:text-text1-dark";
const SMALL_BUTTON =
  "rounded-sm border border-black/10 px-space-2 py-space-1 text-label font-semibold text-text1 hover:bg-bg focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 disabled:opacity-50 dark:border-white/10 dark:text-text1-dark dark:hover:bg-bg-dark";

const LISTS = [
  { key: "constraints", title: "Constraints", one: "constraint", hint: "What the result has to respect." },
  { key: "non_goals", title: "Not part of this task", one: "exclusion", hint: "What nobody should expect from it." },
  { key: "assumptions", title: "Assumptions", one: "assumption", hint: "What Claude took to be true. Correct any that isn't." },
] as const;

/** Why the spec can't be planned from yet, or null when it can. The backend
 * checks the same (`spec_text.ready_spec`). */
function notReady(spec: TaskSpec): string | null {
  const written = spec.capabilities.filter((c) => c.intent.trim() || c.success.trim());
  if (written.length === 0) return "Add at least one capability.";
  const half = written.find((c) => !c.intent.trim() || !c.success.trim());
  if (half) return `${half.id} needs both what it does and how you'll know it works.`;
  const open = spec.questions.filter((q) => q.question.trim() && !q.ask_during_run && !q.answer.trim()).length;
  if (open > 0) return `${open} ${open === 1 ? "question is" : "questions are"} still open: answer, or let an agent ask you.`;
  return null;
}

function replaced<T>(items: T[], index: number, item: T): T[] {
  return items.map((old, i) => (i === index ? item : old));
}

function without<T>(items: T[], index: number): T[] {
  return items.filter((_, i) => i !== index);
}

function Section({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="mt-space-5">
      <h3 id={id} className="text-small font-bold text-text1 dark:text-text1-dark">
        {title}
      </h3>
      <p className="mt-[2px] text-label text-text2 dark:text-text2-dark">{hint}</p>
      <div className="mt-space-2 flex flex-col gap-space-3">{children}</div>
    </section>
  );
}

interface SpecReviewProps {
  spec: TaskSpec;
  onChange: (spec: TaskSpec) => void;
  onApprove: () => void;
  /** Agents are being planned from the spec: it can't be edited meanwhile. */
  planning: boolean;
  /** The agents on show were planned from this spec: it is folded away. */
  planned: boolean;
  /** A run is starting, so nothing else may be planned. */
  disabled: boolean;
}

/** Story 2.4: the drafted spec, to edit and approve before any agent is
 * planned. Each open question has to be answered or left for an agent. */
export default function SpecReview({ spec, onChange, onApprove, planning, planned, disabled }: SpecReviewProps) {
  const headingId = useId();
  const problemId = useId();
  const problem = notReady(spec);
  const [reopened, setReopened] = useState(false);

  if (planned && !reopened) {
    return (
      <div
        data-testid="spec-review"
        className="mt-space-5 flex items-center justify-between gap-space-3 rounded-md border border-line bg-surface px-space-4 py-space-3 dark:border-white/10 dark:bg-surface-dark"
      >
        <p className="text-small text-text1 dark:text-text1-dark">
          Spec approved: {spec.capabilities.length} {spec.capabilities.length === 1 ? "capability" : "capabilities"}
        </p>
        <button type="button" disabled={disabled} onClick={() => setReopened(true)} className={SMALL_BUTTON}>
          Open the spec
        </button>
      </div>
    );
  }

  const setCapability = (index: number, change: Partial<SpecCapability>) =>
    onChange({ ...spec, capabilities: replaced(spec.capabilities, index, { ...spec.capabilities[index], ...change }) });
  const setQuestion = (index: number, change: Partial<SpecQuestion>) =>
    onChange({ ...spec, questions: replaced(spec.questions, index, { ...spec.questions[index], ...change }) });

  function addCapability() {
    // Never an id that is in use; removing one doesn't renumber the others.
    const last = Math.max(0, ...spec.capabilities.map((c) => Number(c.id.replace("CAP-", "")) || 0));
    onChange({ ...spec, capabilities: [...spec.capabilities, { id: `CAP-${last + 1}`, intent: "", success: "" }] });
  }

  return (
    <section
      aria-labelledby={headingId}
      data-testid="spec-review"
      className="mt-space-5 rounded-md border border-line bg-surface px-space-4 py-space-4 dark:border-white/10 dark:bg-surface-dark"
    >
      <h2 id={headingId} className="text-body font-bold text-text1 dark:text-text1-dark">
        Review the spec
      </h2>
      <p className="mt-space-1 text-small text-text2 dark:text-text2-dark">
        Agents are planned from this, and each one is given it. Change anything that isn&apos;t right.
      </p>

      <fieldset disabled={planning || disabled} className="min-w-0">
        {spec.questions.length > 0 && (
          <Section title="Open questions" hint="Only you can decide these.">
            {spec.questions.map((question, index) => (
              <div key={index} data-testid="spec-question">
                <label className="block text-small text-text1 dark:text-text1-dark">
                  {question.question}
                  <textarea
                    rows={1}
                    value={question.ask_during_run ? "" : question.answer}
                    disabled={question.ask_during_run}
                    placeholder={question.ask_during_run ? "An agent will ask you" : "Your answer"}
                    onChange={(event) => setQuestion(index, { answer: event.target.value })}
                    className={`mt-space-1 ${FIELD}`}
                  />
                </label>
                <label className="mt-space-1 flex items-center gap-space-2 text-label text-text2 dark:text-text2-dark">
                  <input
                    type="checkbox"
                    checked={question.ask_during_run}
                    onChange={(event) => setQuestion(index, { ask_during_run: event.target.checked })}
                    className="accent-[var(--theme-accent)]"
                  />
                  Let the agent ask me during the run
                </label>
              </div>
            ))}
          </Section>
        )}

        <Section title="Why" hint="The need behind the task.">
          <textarea
            aria-label="Why"
            rows={2}
            value={spec.why}
            onChange={(event) => onChange({ ...spec, why: event.target.value })}
            className={FIELD}
          />
        </Section>

        <Section title="Capabilities" hint="What the result must do, and how you'll know it does.">
          {spec.capabilities.map((capability, index) => (
            <div
              key={capability.id}
              role="group"
              aria-label={capability.id}
              className="rounded-sm border border-line p-space-3 dark:border-white/10"
            >
              <div className="flex items-center justify-between gap-space-2">
                <span className="font-mono text-label font-bold text-text1 dark:text-text1-dark">{capability.id}</span>
                <button
                  type="button"
                  aria-label={`Remove ${capability.id}`}
                  onClick={() => onChange({ ...spec, capabilities: without(spec.capabilities, index) })}
                  className={SMALL_BUTTON}
                >
                  Remove
                </button>
              </div>
              <label className="mt-space-2 block text-label text-text2 dark:text-text2-dark">
                What it does
                <textarea
                  rows={2}
                  value={capability.intent}
                  onChange={(event) => setCapability(index, { intent: event.target.value })}
                  className={`mt-space-1 ${FIELD}`}
                />
              </label>
              <label className="mt-space-2 block text-label text-text2 dark:text-text2-dark">
                It works when
                <textarea
                  rows={2}
                  value={capability.success}
                  onChange={(event) => setCapability(index, { success: event.target.value })}
                  className={`mt-space-1 ${FIELD}`}
                />
              </label>
            </div>
          ))}
          <button type="button" onClick={addCapability} className={`self-start ${SMALL_BUTTON}`}>
            Add a capability
          </button>
        </Section>

        {LISTS.map(({ key, title, one, hint }) => (
          <Section key={key} title={title} hint={hint}>
            {spec[key].map((item, index) => (
              <div key={index} className="flex items-start gap-space-2">
                <textarea
                  aria-label={`${title} ${index + 1}`}
                  rows={2}
                  value={item}
                  onChange={(event) => onChange({ ...spec, [key]: replaced(spec[key], index, event.target.value) })}
                  className={FIELD}
                />
                <button
                  type="button"
                  aria-label={`Remove ${one} ${index + 1}`}
                  onClick={() => onChange({ ...spec, [key]: without(spec[key], index) })}
                  className={SMALL_BUTTON}
                >
                  Remove
                </button>
              </div>
            ))}
            <button
              type="button"
              onClick={() => onChange({ ...spec, [key]: [...spec[key], ""] })}
              className={`self-start ${SMALL_BUTTON}`}
            >
              Add {one === "constraint" ? "a" : "an"} {one}
            </button>
          </Section>
        ))}
      </fieldset>

      <p id={problemId} role="status" className="mt-space-5 text-small text-text2 dark:text-text2-dark">
        {problem}
      </p>
      <button
        type="button"
        onClick={() => {
          setReopened(false);
          onApprove();
        }}
        disabled={problem !== null || planning || disabled}
        aria-describedby={problemId}
        className="mt-space-2 rounded-sm bg-accent px-space-4 py-space-2 text-small font-semibold text-on-accent shadow-[inset_0_0_0_1px_var(--theme-accent-rim),0_2px_8px_rgba(var(--theme-glow),.28)] transition-transform active:scale-[0.98] focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-edge focus-visible:outline-offset-2 disabled:opacity-50"
      >
        {planning ? "Planning agents…" : "Approve spec and plan agents"}
      </button>
    </section>
  );
}
