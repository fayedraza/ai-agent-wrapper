/** "+12 −3", as in a pull request; nothing when the lines weren't counted. */
export default function LineCounts({ added, removed }: { added?: number | null; removed?: number | null }) {
  if (added == null || removed == null) return null;
  return (
    <span className="whitespace-nowrap font-mono text-label font-semibold">
      <span className="sr-only">
        {added} lines added, {removed} removed
      </span>
      <span aria-hidden className="text-[#1A7F37] dark:text-[#4AC26B]">
        +{added.toLocaleString()}
      </span>{" "}
      <span aria-hidden className="text-status-failed dark:text-status-failed-dark">
        −{removed.toLocaleString()}
      </span>
    </span>
  );
}

/** The lines of several files together; not known if any file's aren't. */
export function totalLines(files: { added?: number | null; removed?: number | null }[]) {
  const known = files.every((file) => file.added != null && file.removed != null);
  if (!known) return { added: null, removed: null };
  return {
    added: files.reduce((sum, file) => sum + (file.added ?? 0), 0),
    removed: files.reduce((sum, file) => sum + (file.removed ?? 0), 0),
  };
}
