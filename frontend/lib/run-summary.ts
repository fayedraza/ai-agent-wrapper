/** The figures of a run's summary (Epic 5). Pure, so they can be checked
 * without a browser. */

import type { RunAgentView, ToolCallRecord } from "@/lib/runs-api";

/** "12% over", "8% under", "as estimated" or, far off, "64 times the
 * estimate"; null without both figures. */
export function difference(actual: number | null | undefined, estimate: number | null | undefined): string | null {
  if (actual == null || estimate == null || estimate <= 0) return null;
  const percent = Math.round(((actual - estimate) / estimate) * 100);
  if (percent === 0) return "as estimated";
  if (percent >= 900) return `${Math.round(actual / estimate).toLocaleString()} times the estimate`;
  return `${Math.abs(percent).toLocaleString()}% ${percent > 0 ? "over" : "under"}`;
}

/** Input and output together; null when none were recorded. */
export function tokensUsed(agent: RunAgentView): number | null {
  if (agent.input_tokens == null && agent.output_tokens == null) return null;
  return (agent.input_tokens ?? 0) + (agent.output_tokens ?? 0);
}

export interface ReplayStep {
  nodeId: string;
  /** Milliseconds since the agent started; null if either time is unknown. */
  after: number | null;
  /** Tokens used while it worked from this node; null when not recorded. */
  tokens: number | null;
  /** The tool calls it made meanwhile. */
  calls: ToolCallRecord[];
}

export interface Replay {
  steps: ReplayStep[];
  /** Tokens used before the first node: its task and what it was given. */
  before: number | null;
  /** What the steps and `before` add up to. */
  total: number | null;
}

/** The tools called, in order of first use: "get_card ×12, list_sets". */
export function toolNames(calls: ToolCallRecord[]): string {
  const counts = new Map<string, number>();
  for (const call of calls) {
    const name = call.outcome === "ok" ? call.tool : `${call.tool} (${call.outcome})`;
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  return [...counts].map(([name, count]) => (count > 1 ? `${name} ×${count}` : name)).join(", ");
}

/** The route an agent really took, node by node, in the order it reported. */
export function replayOf(agent: RunAgentView): Replay {
  const entered = agent.entered_nodes ?? [];
  const cancelled = (agent.cancelled_input_tokens ?? 0) + (agent.cancelled_output_tokens ?? 0);
  const total = tokensUsed(agent) ?? (cancelled > 0 ? cancelled : null);
  const start = agent.started_at ? Date.parse(agent.started_at) : NaN;
  const steps = entered.map((step, index) => {
    const next = entered[index + 1];
    const end = next ? next.tokens_before : total;
    const from = Date.parse(step.at);
    const until = next ? Date.parse(next.at) : Infinity;
    return {
      nodeId: step.node_id,
      after: Number.isFinite(from - start) ? Math.max(0, from - start) : null,
      tokens: step.tokens_before != null && end != null ? Math.max(0, end - step.tokens_before) : null,
      calls: (agent.tool_calls ?? []).filter((call) => {
        const at = Date.parse(call.at);
        // A call made before the first node belongs to the first.
        return at < until && (index === 0 || at >= from);
      }),
    };
  });
  return { steps, before: entered[0]?.tokens_before ?? null, total };
}
