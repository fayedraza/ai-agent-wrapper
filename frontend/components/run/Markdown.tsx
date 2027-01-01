import { Fragment, type ReactNode } from "react";

/**
 * What an agent wrote, laid out: headings, lists, tables, code blocks, bold
 * and code. Built as plain elements, never as HTML from the text, so nothing
 * an agent writes can become a link, an image or a script.
 */

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/;

function Inline({ text }: { text: string }) {
  return (
    <>
      {text.split(INLINE).map((part, index) => {
        if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
          return (
            <code
              key={index}
              className="rounded-[4px] bg-black/5 px-[3px] font-mono text-[0.92em] [overflow-wrap:anywhere] dark:bg-white/10"
            >
              {part.slice(1, -1)}
            </code>
          );
        }
        if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </>
  );
}

const cells = (line: string) =>
  line
    .trim()
    .replace(/^\||\|$/g, "")
    .split("|")
    .map((cell) => cell.trim());
const isRow = (line: string | undefined) => line !== undefined && line.trim().startsWith("|");
const isRule = (line: string | undefined) => line !== undefined && /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/.test(line) && line.includes("|");
const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const ITEM = /^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$/;
const HEADING = /^#{1,6}\s+(.*)$/;

export default function Markdown({ text }: { text: string }) {
  const lines = text.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const key = blocks.length;
    const fence = FENCE.exec(line);
    if (fence) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !(lines[i].trim().startsWith(fence[1]) && lines[i].trim().replace(/[`~]/g, "") === "")) body.push(lines[i++]);
      i += 1;
      blocks.push(
        <pre key={key} tabIndex={0} className="overflow-x-auto rounded-sm border border-black/10 p-space-2 font-mono text-label dark:border-white/10">
          {body.join("\n")}
        </pre>
      );
      continue;
    }
    if (isRow(line) && isRule(lines[i + 1])) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (isRow(lines[i])) rows.push(cells(lines[i++]));
      blocks.push(
        <div key={key} tabIndex={0} role="group" aria-label="Table" className="overflow-x-auto">
          <table className="border-collapse text-left text-label">
            <thead>
              <tr>
                {head.map((cell, c) => (
                  <th
                    key={c}
                    className="border border-black/10 px-space-2 py-space-1 align-top font-semibold [overflow-wrap:anywhere] dark:border-white/15"
                  >
                    <Inline text={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>
                  {head.map((_, c) => (
                    <td
                      key={c}
                      className="border border-black/10 px-space-2 py-space-1 align-top [overflow-wrap:anywhere] dark:border-white/15"
                    >
                      <Inline text={row[c] ?? ""} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }
    if (ITEM.test(line)) {
      const items: { depth: number; text: string }[] = [];
      for (let item = ITEM.exec(lines[i]); item; item = i < lines.length ? ITEM.exec(lines[i]) : null) {
        items.push({ depth: Math.min(3, Math.floor(item[1].length / 2)), text: item[2] });
        i += 1;
      }
      const ordered = /^\s*\d/.test(line);
      const List = ordered ? "ol" : "ul";
      blocks.push(
        <List key={key} className={`${ordered ? "list-decimal" : "list-disc"} pl-space-5`}>
          {items.map((item, n) => (
            <li key={n} style={{ marginLeft: item.depth * 16 }} className="[overflow-wrap:anywhere]">
              <Inline text={item.text} />
            </li>
          ))}
        </List>
      );
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push(
        <p key={key} className="font-bold [overflow-wrap:anywhere]">
          <Inline text={heading[1]} />
        </p>
      );
      i += 1;
      continue;
    }
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const paragraph: string[] = [];
    do paragraph.push(lines[i++]);
    while (i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !ITEM.test(lines[i]) && !HEADING.test(lines[i]) && !isRow(lines[i]));
    blocks.push(
      <p key={key} className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
        <Inline text={paragraph.join("\n")} />
      </p>
    );
  }
  return <div className="flex flex-col gap-space-2">{blocks}</div>;
}
