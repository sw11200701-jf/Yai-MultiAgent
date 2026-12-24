import type { ReactNode } from 'react';
import styles from './multiagent-chat.module.css';

// A deliberately small, text-only subset. Model output never creates links,
// requests external resources, or injects HTML. Unknown formats remain text.
function inline(value: string) {
  return value.split(/(\*\*[^*\n]{1,500}\*\*|\x60[^\x60\n]{1,500}\x60)/g).map((token, i) =>
    i % 2 === 0 ? token : token.startsWith('**')
      ? <b key={i}>{token.slice(2, -2)}</b> : <code key={i}>{token.slice(1, -1)}</code>);
}

function cells(line: string) {
  if (!line.includes('|') || line.includes('\\|') || line.includes('\x60')) return [];
  return line.trim().replace(/^\||\|$/g, '').split('|').map(x => x.trim());
}

export default function AnswerBody({ text }: { text: string }) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let start = 0;
  function flush(end: number) {
    const content = lines.slice(start, end).join('\n').trim();
    if (content) blocks.push(<p key={'p' + start}>{inline(content)}</p>);
  }
  if (text.includes('\x60\x60\x60')) return <p>{text}</p>;
  for (let i = 0; i < lines.length; i++) {
    const title = lines[i].match(/^#{1,4}\s+(.+)$/);
    if (title) {
      flush(i);
      blocks.push(<h4 key={'h' + i}>{inline(title[1])}</h4>);
      start = i + 1;
      continue;
    }
    const head = cells(lines[i]);
    if (head.length < 2 || head.length > 16 || i + 2 >= lines.length) continue;
    const delimiter = cells(lines[i + 1]);
    if (delimiter.length !== head.length || !delimiter.every(x => /^:?-{3,}:?$/.test(x))) continue;
    let end = i + 2;
    const data: string[][] = [];
    while (end < lines.length) {
      const row = cells(lines[end]);
      if (row.length !== head.length) break;
      data.push(row);
      end++;
    }
    if (!data.length || (end < lines.length && lines[end].trim().startsWith('|'))) continue;
    flush(i);
    blocks.push(<div key={'t' + i} className={styles.grid} role="region" tabIndex={0} aria-label="结果表格">
      <table><thead><tr>{head.map((x, j) => <th key={j} scope="col">{inline(x)}</th>)}</tr></thead>
        <tbody>{data.map((row, k) => <tr key={k}>{row.map((x, j) =>
          <td key={j} data-label={head[j].replace(/\*\*/g, '')}><span>{inline(x)}</span></td>)}</tr>)}</tbody>
      </table>
    </div>);
    start = end;
    i = end - 1;
  }
  flush(lines.length);
  return <>{blocks}</>;
}
