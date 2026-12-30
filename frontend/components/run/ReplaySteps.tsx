import { formatDuration, formatTokenCount } from "@/lib/format";
import { replayOf, toolNames } from "@/lib/run-summary";
import type { RunAgentView } from "@/lib/runs-api";

/** The route an agent took, one step per context node it entered, with the
 * tokens and tool calls of each (Story 5.2). */
export default function ReplaySteps({ agent }: { agent: RunAgentView }) {
  const { steps, before, total } = replayOf(agent);
  if (steps.length === 0) {
    return (
      <p className="mb-space-4 text-small text-text2 dark:text-text2-dark">
        This agent didn&apos;t report which context nodes it worked from, so there is no route to replay. The plan is shown
        instead.
      </p>
    );
  }
  const topics = new Map(agent.nodes.map((node) => [node.node_id, node.topic]));
  const planned = agent.flight_path ?? [];
  const about = agent.tokens_estimated ? "at least " : "about ";
  return (
    <section aria-label="Steps taken" className="mb-space-5 text-small text-text1 dark:text-text1-dark">
      <ol className="flex flex-col gap-space-2">
        {steps.map((step, index) => {
          const place = planned.indexOf(step.nodeId);
          return (
            <li key={index} data-testid="replay-step" className="flex gap-space-3">
              <span
                aria-hidden
                className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-accent text-label font-bold text-on-accent"
              >
                {index + 1}
              </span>
              <div className="min-w-0">
                <p className="break-words font-semibold">{topics.get(step.nodeId) ?? step.nodeId}</p>
                <p className="text-label text-text2 dark:text-text2-dark">
                  {[
                    step.after === null ? null : `after ${formatDuration(step.after / 1000)}`,
                    step.tokens === null ? "tokens not recorded" : `${about}${formatTokenCount(step.tokens)} tokens`,
                    planned.length === 0 ? null : place < 0 ? "not on the planned path" : `planned as stop ${place + 1}`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
                {step.calls.length > 0 && (
                  <p className="break-words text-label text-text2 dark:text-text2-dark">
                    Tools: {toolNames(step.calls)}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {total !== null && before !== null && (
        <p data-testid="replay-total" className="mt-space-2 text-label text-text2 dark:text-text2-dark">
          {formatTokenCount(before)} tokens before the first step (its task and what it was given), {formatTokenCount(total)} in all.
        </p>
      )}
    </section>
  );
}
