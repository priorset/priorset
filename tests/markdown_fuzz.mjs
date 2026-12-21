// Runs the browser's Markdown renderer (taken from app.js as shipped) over hostile and random input and checks
// that its output contains only the HTML it is allowed to make. Used by tests/test_markdown.py; needs Node 18+.
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../src/priorset/web/app.js', import.meta.url), 'utf8');
const cut = (start, end) => {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from);
  if (from < 0 || to < 0) throw new Error(`app.js no longer has ${start} ... ${end}`);
  return source.slice(from, to);
};
const code = cut('const ESC', 'const int') + cut('// --- Markdown', '// --- Sidebar');
const { markdown } = new Function(`${code}; return { markdown };`)();

// Everything the renderer may produce. Once these are removed, no raw < > or " may be left.
const ALLOWED = [
  /<\/?(p|br|strong|em|code|pre|h[1-4]|ul|ol|li|blockquote)>/g,
  /<a href="https?:\/\/[^"<>\s]*" target="_blank" rel="noopener noreferrer">/g,
  /<a href="\/notes\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}" data-link>/g,
  /<\/a>/g,
];
function problem(input) {
  const html = markdown(input);
  let rest = html;
  for (const pattern of ALLOWED) rest = rest.replace(pattern, '');
  if (/[<>"]/.test(rest)) return { input, html, why: 'markup outside the allowed set' };
  let depth = 0;
  for (const tag of html.match(/<\/?a\b/g) || []) {
    depth += tag === '<a' ? 1 : -1;
    if (depth > 1) return { input, html, why: 'a link inside a link' };
  }
  return null;
}

const UUID = '0193a7b2-1c2d-7e3f-8a9b-0c1d2e3f4a5b';

// Ordinary notes render as before.
const EXPECTED = [
  ['Use **bold**, *italics* and `pool.py`.', '<p>Use <strong>bold</strong>, <em>italics</em> and <code>pool.py</code>.</p>'],
  ['See [the docs](https://x.dev/a?b=1&c=2) or https://y.dev/z.', '<p>See <a href="https://x.dev/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">the docs</a> or <a href="https://y.dev/z." target="_blank" rel="noopener noreferrer">https://y.dev/z.</a></p>'],
  [`Fixed in ps:${UUID}, see (https://y.dev).`, `<p>Fixed in <a href="/notes/${UUID}" data-link>ps:${UUID}</a>, see (<a href="https://y.dev" target="_blank" rel="noopener noreferrer">https://y.dev</a>).</p>`],
  ['## Cause\n\nThe pool ran out.\n\n- one\n- two', '<h2>Cause</h2><p>The pool ran out.</p><ul><li>one</li><li>two</li></ul>'],
  ['a < b && c > "d"', '<p>a &lt; b &amp;&amp; c &gt; &quot;d&quot;</p>'],
];
for (const [input, want] of EXPECTED) {
  const got = markdown(input);
  if (got !== want) { console.log(JSON.stringify({ input, got, want, why: 'ordinary Markdown changed' })); process.exit(1); }
}
const HOSTILE = [
  '<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg onload=alert(1)>',
  '[x](javascript:alert(1))', '[x](JaVaScRiPt:alert(1))', '[x]( javascript:alert(1))', '[x](data:text/html,<b>)',
  '[x](https://a.com"onmouseover="alert(1))', '[x](https://a.com/(https://b.com/"onmouseover=alert`1`)',
  '[x](https://a.com/(https://b.com/x=1 y)', `[x](https://a.com/ps:${UUID})`, `https://a.com/ps:${UUID}`,
  `[see https://b.com](https://a.com)`, `[ps:${UUID}](https://a.com)`, '**[x](https://a.com/**)**',
  '*a [x](https://a.com/*b*) c*', '`[x](https://a.com)`', '[`x`](https://a.com/`y`)', '\u00000\u0000',
  '> <b>quote</b>', '- <i>item</i>', '# <h1>', '```\n<script>\n```', '&lt;script&gt;', "'><a href='x'>",
];
for (const input of HOSTILE) {
  const found = problem(input);
  if (found) { console.log(JSON.stringify(found)); process.exit(1); }
}

// Random input built from the characters and fragments the rules react to.
const PARTS = ['[', ']', '(', ')', '<', '>', '"', "'", '`', '*', '**', ' ', '\n', '#', '> ', '- ', '1. ', '&',
  'https://', 'http://a.b/', 'ps:', UUID, 'x', 'onerror=', '=', '/', ':', '\u0000', 'javascript:'];
let seed = 7;
const random = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
for (let i = 0; i < 30000; i++) {
  let input = '';
  for (let j = 0, n = 1 + random(24); j < n; j++) input += PARTS[random(PARTS.length)];
  const found = problem(input);
  if (found) { console.log(JSON.stringify(found)); process.exit(1); }
}
console.log('ok');
