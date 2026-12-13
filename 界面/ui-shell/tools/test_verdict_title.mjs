/* 2026-12-13：钉住判定卡标题分支——reason 不是 ok 时，level=low 不许说「未发现异常」。
 * 复现用户截图：静态 AI 图，p=0.29 / level=low / reason=no_result，卡片却写「未发现异常迹象」。
 */
import fs from 'node:fs';

const SRC = fs.readFileSync('界面/web/monitor-core.js', 'utf8');

function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`找不到 function ${name}`);
  const j = src.indexOf('{', i);
  let depth = 0, str = null, k = j;
  for (; k < src.length; k++) {
    const ch = src[k];
    if (str) { if (ch === '\\') { k++; continue; } if (ch === str) str = null; continue; }
    if (ch === '"' || ch === "'" || ch === '`') { str = ch; continue; }
    if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) { k++; break; } }
  }
  return src.slice(i, k);
}

const reasonFn = extractFn(SRC, 'insufficientReason');
// 注意：stateLabel() 里也有 case 'insufficient'，要挑渲染分支那个（后面紧跟 lvlS）。
let a = -1;
for (let i = SRC.indexOf("case 'insufficient':"); i >= 0; i = SRC.indexOf("case 'insufficient':", i + 1)) {
  if (SRC.slice(i, i + 400).includes('const lvlS')) { a = i; break; }
}
const b = a >= 0 ? SRC.indexOf("case 'ok':", a) : -1;
if (a < 0 || b < 0) throw new Error('找不到渲染分支的 insufficient');
const block = SRC.slice(a, b);

const insufficientReason = new Function('heavyFromGrades', 'isFinite', 'Math', 'String', 'Number',
  `${reasonFn}\nreturn insufficientReason;`)(() => null, isFinite, Math, String, Number);

const render = new Function('state', 'summary', 'frame', 'fused', 'insufficientReason', 'subFromSession',
  `let title = '', sub = '';
   switch (state) { ${block} }
   return { title, sub };`);

const cases = [
  {
    name: '静态 AI 图：本帧 insufficient + 场级 low/no_result（用户截图那个）',
    state: 'insufficient',
    summary: { level: 'low', reason: 'no_result', heavy_ratio: 0.972, counters: { no_result: 129, no_face_upstream: 6 } },
    test: (r) => r.title === '证据不足',
  },
  {
    name: '场级 high（已锁定高危）→ 仍显示高风险',
    state: 'insufficient',
    summary: { level: 'high', reason: 'ok' },
    test: (r) => r.title === '高风险迹象',
  },
  {
    name: '场级 low + ok（真低风险）→ 仍显示未发现异常',
    state: 'insufficient',
    summary: { level: 'low', reason: 'ok' },
    test: (r) => r.title === '未发现异常迹象',
  },
  {
    name: '场级 low + degraded → 证据不足',
    state: 'insufficient',
    summary: { level: 'low', reason: 'degraded', heavy_ratio: 0.9 },
    test: (r) => r.title === '证据不足',
  },
  {
    name: '无场级信息 → 证据不足',
    state: 'insufficient',
    summary: null,
    test: (r) => r.title === '证据不足',
  },
];

let pass = 0, fail = 0;
for (const c of cases) {
  const r = render(c.state, c.summary, {}, { fused: {} }, insufficientReason, undefined);
  const ok = c.test(r);
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${c.name}  -> title=${JSON.stringify(r.title)}`);
  ok ? pass++ : fail++;
}
console.log(`\n${pass} 通过 / ${fail} 失败 / ${cases.length} 项`);
process.exit(fail ? 1 : 0);
