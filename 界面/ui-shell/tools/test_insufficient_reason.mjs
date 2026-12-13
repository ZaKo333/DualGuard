/* 2026-12-13：钉住「证据不足」话术的判定条件。
 * 背景：静态 AI 生成图实测 reason=no_result + level=low + p=0.29，
 * 页面却显示「未发现异常迹象」（level 有值就直接当结论）。
 * 修法：只有 reason=ok 的 level 才算"已下结论"。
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

const body = extractFn(SRC, 'insufficientReason');
const sandbox = { heavyFromGrades: () => null, isFinite, Math, String, Number };
const fn = new Function('heavyFromGrades', 'isFinite', 'Math', 'String', 'Number',
  `${body}\nreturn insufficientReason;`)(sandbox.heavyFromGrades, isFinite, Math, String, Number);

const cases = [
  {
    name: '静态 AI 图：low + no_result（本次 bug）',
    m: { level: 'low', reason: 'no_result', heavy_ratio: 0.972, counters: { no_result: 129, no_face_upstream: 6 } },
    test: (s) => s !== '' && /证据不足|磨平|没拿到结论/.test(s),
  },
  {
    name: '真·低风险：low + ok → 不说话',
    m: { level: 'low', reason: 'ok', heavy_ratio: 0.1 },
    test: (s) => s === '',
  },
  {
    name: 'high + ok → 不说话（别把已锁定高危讲成糊了）',
    m: { level: 'high', reason: 'ok', heavy_ratio: 0.5 },
    test: (s) => s === '',
  },
  {
    name: 'high + degraded（旧顺序 bug 残留）→ 不说话',
    m: { level: 'high', reason: 'degraded', heavy_ratio: 0.9 },
    test: (s) => s === '',
  },
  {
    name: 'low + degraded + 磨皮 → 说磨皮',
    m: { level: 'low', reason: 'degraded', heavy_ratio: 0.9 },
    test: (s) => /磨平/.test(s),
  },
  {
    name: 'low + no_frames → 说没连上',
    m: { level: 'low', reason: 'no_frames' },
    test: (s) => /还没收到画面帧/.test(s),
  },
];

let pass = 0, fail = 0;
for (const c of cases) {
  const got = fn({ fused: {} }, c.m);
  const ok = c.test(got);
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${c.name}  -> ${JSON.stringify(got)}`);
  ok ? pass++ : fail++;
}
console.log(`\n${pass} 通过 / ${fail} 失败 / ${cases.length} 项`);
process.exit(fail ? 1 : 0);
