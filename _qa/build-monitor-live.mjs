/*
 * build-monitor-live.mjs —— 把 monitor.html 的「实时监控」段搬进外壳用的构建脚本
 *
 * 产物（全部写进 前端整合V3/web/）：
 *   monitor-live.css       把 monitor-core.css 的每条选择器收进 #monLive 作用域
 *   monitor-live.js        monitor-core.js 的作用域补丁版（$ / $$ 默认根改成 #monLive）
 *   monitor-live.html      模板片段（<template> 里用），供 route-settings.js 克隆
 *
 * 用法：node _qa/build-monitor-live.mjs
 */
import fs from 'node:fs';
import path from 'node:path';

const ROOT = 'D:/设置/项目/AI Synthetic Audio-Visual Dual-Mode Authenticity Verification System';
const WEB = path.join(ROOT, '界面/web');
const SRC_MON = path.join(WEB, 'monitor.html');
const SRC_CSS = path.join(WEB, 'monitor-core.css');
const SRC_JS = path.join(WEB, 'monitor-core.js');

const SCOPE = '[data-monitor]';

/* ---------------- CSS 作用域化 ---------------- */

function scopeSelectors(sel, scope) {
  return sel
    .split(/,(?![^()]*\))/)
    .map((raw) => {
      const t = raw.trim();
      if (!t) return t;
      if (t.startsWith(scope)) return t;
      if (/^:root(?![\w-])/.test(t)) return t.replace(/^:root/, scope);
      if (/^html(?![\w-])/.test(t)) return t.replace(/^html/, scope);
      if (/^body(?![\w-])/.test(t)) return t.replace(/^body/, scope);
      return `${scope} ${t}`;
    })
    .join(',');
}

function readBlock(src, from) {
  // 从 { 开始读到配对的 }，返回 [body, nextIndex]
  let i = from + 1;
  let depth = 1;
  let str = null;
  while (i < src.length && depth > 0) {
    const ch = src[i];
    if (str) {
      if (ch === '\\') { i += 2; continue; }
      if (ch === str) str = null;
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") { str = ch; i++; continue; }
    if (ch === '{') depth++;
    else if (ch === '}') depth--;
    i++;
  }
  return [src.slice(from + 1, i - 1), i];
}

function scopeCss(src, scope) {
  let out = '';
  let i = 0;
  const n = src.length;
  while (i < n) {
    const ch = src[i];
    if (/\s/.test(ch)) { out += ch; i++; continue; }
    if (src.startsWith('/*', i)) {
      const e = src.indexOf('*/', i + 2);
      const end = e < 0 ? n : e + 2;
      out += src.slice(i, end);
      i = end;
      continue;
    }
    if (ch === '@') {
      // 读前导直到 { 或 ;
      let j = i;
      let str = null;
      while (j < n) {
        const c = src[j];
        if (str) {
          if (c === '\\') { j += 2; continue; }
          if (c === str) str = null;
          j++;
          continue;
        }
        if (c === '"' || c === "'") { str = c; j++; continue; }
        if (c === '{' || c === ';') { j++; break; }
        j++;
      }
      const prelude = src.slice(i, j);
      if (prelude.trimEnd().endsWith(';')) { out += prelude; i = j; continue; }
      const [body, next] = readBlock(src, j - 1);
      const name = (prelude.match(/^@([\w-]+)/) || [])[1] || '';
      if (name === 'media' || name === 'supports' || name === 'layer' || name === 'container') {
        out += `${prelude}${scopeCss(body, scope)}}`;
      } else {
        out += `${prelude}${body}}`;
      }
      i = next;
      continue;
    }
    // 普通规则
    let j = i;
    let str = null;
    let paren = 0;
    while (j < n) {
      const c = src[j];
      if (str) {
        if (c === '\\') { j += 2; continue; }
        if (c === str) str = null;
        j++;
        continue;
      }
      if (c === '"' || c === "'") { str = c; j++; continue; }
      if (c === '(') paren++;
      else if (c === ')') paren--;
      else if (c === '{' && paren === 0) break;
      j++;
    }
    if (j >= n) { out += src.slice(i); break; }
    const selectors = src.slice(i, j);
    const [body, next] = readBlock(src, j);
    out += `${scopeSelectors(selectors, scope)}{${body}}`;
    i = next;
  }
  return out;
}

/* ---------------- HTML 片段抽取 ---------------- */

const monLines = fs.readFileSync(SRC_MON, 'utf8').split(/\r?\n/);
const sliceLines = (from, to) => monLines.slice(from - 1, to).join('\n');

/* 三个一级页面按 id 现找边界，别再写死行号。
   2026-12-09 17:1x 踩过：monitor.html 改了 4 行之后，写死的 652/816/866 全部右移 4，
   切出来的片段少了 <section> 开头、多了下一个页面的开头，tplMonHistory 直接消失。
   同一批写死行号还坑了实时监控（172..651 → 实际 168..645），整段布局散架。 */
const findLine = (re, from = 0) => {
  for (let i = from; i < monLines.length; i += 1) if (re.test(monLines[i])) return i;
  return -1;
};
const need = (idx, what) => {
  if (idx < 0) throw new Error(`monitor.html 里找不到 ${what}`);
  return idx;
};
const fragLines = (a, b) => monLines.slice(a, b + 1).join('\n');

/* <section id="view-xxx"> … </section>（含两端） */
const sectionRange = (id) => {
  const start = need(findLine(new RegExp(`^\\s*<section[^>]*id="view-${id}"`)), `view-${id}`);
  const end = need(findLine(/^\s*<\/section>\s*$/, start), `view-${id} 的 </section>`);
  const text = fragLines(start, end);
  if (!text.trimEnd().endsWith('</section>')) throw new Error(`view-${id} 片段结尾不是 </section>`);
  return text;
};

/* 以某一行开头、到下一个「整行等于 X」为止（含两端） */
const untilLine = (startRe, endRe, what) => {
  const s = need(findLine(startRe), what);
  const e = need(findLine(endRe, s + 1), `${what} 的收尾行`);
  return fragLines(s, e);
};

const secLive = sectionRange('live');
const secHistory = sectionRange('history');
const secStats = sectionRange('stats');
const secQa = sectionRange('qa');

const parts = {
  // sprite: <svg class="svg-sprite"> … </svg>
  sprite: untilLine(/<svg class="svg-sprite"/, /^\s*<\/svg>\s*$/, 'svg-sprite'),
  // bannerStack + frameError 两块，到「关闭」按钮下面那个 </div> 为止
  topBits: untilLine(/id="bannerStack"/, /^\s*<\/div>\s*$/, 'bannerStack'),
  live: secLive,
  watermark: fragLines(
    need(findLine(/id="demoWatermark"/), 'demoWatermark'),
    need(findLine(/id="demoWatermark"/), 'demoWatermark'),
  ),
  scrim: fragLines(
    need(findLine(/id="scrim"/), 'scrim'),
    need(findLine(/id="scrim"/), 'scrim'),
  ),
  // 三个抽屉：从 settingsDrawer 到 toasts 之前一行（跳过中间空行）
  drawers: (() => {
    const s = need(findLine(/id="settingsDrawer"/), 'settingsDrawer');
    let e = need(findLine(/id="toasts"/), 'toasts') - 1;
    while (e > s && !monLines[e].trim()) e -= 1;
    return fragLines(s, e);
  })(),
  toasts: fragLines(need(findLine(/id="toasts"/), 'toasts'), need(findLine(/id="toasts"/), 'toasts')),
  flash: fragLines(
    need(findLine(/id="lxFlashOverlay"/), 'lxFlashOverlay'),
    need(findLine(/id="lxFlashOverlay"/), 'lxFlashOverlay'),
  ),
  // monitor.html 第 14 行是 <style id="embed-align">，第 18 行是 </style>。
  // 曾经写成 (18, 22)：monitor.html 瘦身后行号右移，把 </head><body> 切进了 CSS，
  // 整份 monitor-live.css 从这里开始解析失败，--muted 等变量全丢（2026-12-09 发现）。
  embedAlign: (() => {
    const s = need(findLine(/<style id="embed-align">/), 'embed-align 开头');
    const e = need(findLine(/^\s*<\/style>\s*$/, s + 1), 'embed-align 的 </style>');
    return fragLines(s, e);
  })(),
  /* 另外三个一级页面：各自搬进外壳自己的 section */
  history: secHistory,
  stats: secStats,
  qa: secQa,
};

/* 片段自检：该有的 id 必须真的在片段里，别再出现"切错位置还构建成功" */
const requiredIn = {
  sprite: ['id="i-monitor"'],
  topBits: ['id="bannerStack"', 'id="frameError"'],
  live: ['id="view-live"', 'id="streamCard"', 'id="lxPanel"'],
  watermark: ['id="demoWatermark"'],
  scrim: ['id="scrim"'],
  drawers: ['id="settingsDrawer"', 'id="debugDrawer"', 'id="sessionDrawer"'],
  toasts: ['id="toasts"'],
  flash: ['id="lxFlashOverlay"'],
  history: ['id="view-history"'],
  stats: ['id="view-stats"'],
  qa: ['id="view-qa"'],
};
for (const [key, needles] of Object.entries(requiredIn)) {
  for (const needle of needles) {
    if (!parts[key].includes(needle)) throw new Error(`片段 ${key} 里没有 ${needle}，切片位置不对`);
  }
}

/* ---------------- JS 补丁 ---------------- */

let js = fs.readFileSync(SRC_JS, 'utf8');
const patches = [];
const missed = [];

function patch(label, from, to) {
  if (!js.includes(from)) {
    missed.push(label);
    patches.push(`MISS  ${label}`);
    return;
  }
  // 用 split/join 而不是 replace：replace 的替换串会把 $$ 当成转义的单个 $
  js = js.split(from).join(to);
  patches.push(`ok    ${label}`);
}

/* 上游 monitor-core.js 一改字，这些补丁会静默落空、产物却照样写出去 —— 那时
   页面看着"构建成功"，实际丢了作用域/少了跳过 hash 之类的修补。所以这里硬失败。 */
function assertPatched() {
  if (!missed.length) return;
  console.error('\n构建中止：以下补丁在 monitor-core.js 里找不到锚点：');
  for (const m of missed) console.error('  - ' + m);
  console.error('\nmonitor-core.js 的对应代码可能改过。先修 build-monitor-live.mjs 里的 from 串，');
  console.error('不要带着缺失的补丁去覆盖 monitor-live.js。\n');
  process.exit(1);
}

patch(
  'qs 作用域收进监控容器',
  "const $ = (sel, root = document) => root.querySelector(sel);\nconst $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));",
  [
    '/* [monitor-live] 四个页面分别住在 #monLive/#monStats/#monHistory/#monQa，选择器按顺序在它们里面找 */',
    "const MON_IDS = ['monLive', 'monStats', 'monHistory', 'monQa'];",
    'const MON_ROOTS = () => {',
    '  const out = [];',
    '  for (const id of MON_IDS) { const n = document.getElementById(id); if (n) out.push(n); }',
    '  return out.length ? out : [document];',
    '};',
    'const $ = (sel, root) => {',
    '  if (root) return root.querySelector(sel);',
    '  for (const r of MON_ROOTS()) { const n = r.querySelector(sel); if (n) return n; }',
    '  return null;',
    '};',
    'const $$ = (sel, root) => {',
    '  if (root) return Array.from(root.querySelectorAll(sel));',
    '  const acc = [];',
    '  for (const r of MON_ROOTS()) { for (const n of r.querySelectorAll(sel)) acc.push(n); }',
    '  return acc;',
    '};',
  ].join('\n'),
);

patch(
  '页面显隐只作用于实时监控容器',
  '  for (const view of $$(\'.view\')) {\n    view.hidden = view.id !== `view-${route}`;\n  }',
  [
    '  {',
    '    /* [monitor-live] 另外三个页面的 section 由外壳导航管理，这里只管 #monLive 里的那个 */',
    "    const _live = document.getElementById('monLive');",
    "    const _views = _live ? Array.from(_live.querySelectorAll('.view')) : [];",
    '    for (const view of _views) view.hidden = view.id !== `view-${route}`;',
    '  }',
  ].join('\n'),
);

patch('不覆写外壳标题', 'document.title = `${ROUTES[route]} · 声影鉴真 SV02`;', '/* 外壳标题由外壳自己管 */');
patch('不改外壳 hash', 'if (updateHash && location.hash !== `#/${route}`) location.hash = `#/${route}`;', '/* 外壳不用 hash 路由 */');
patch('不滚外层窗口', '  window.scrollTo(0, 0);\n', '');
patch('不监听 hashchange', '  window.addEventListener(\'hashchange\', routeFromHash);\n', '');
patch('boot 直接进 live', '  routeFromHash();\n', "  setRoute('live', false);\n");

assertPatched();

/* ---------------- 写出 ---------------- */

const embedCss = parts.embedAlign
  .replace('<style id="embed-align">', '')
  .replace('</style>', '')
  .trim();

/* 切错行号的后果太隐蔽（整份 CSS 从那一行往后静默失效），直接卡住 */
if (/<\/?[a-z!][^>]*>/i.test(embedCss)) {
  console.error('构建中止：embed-align 切片里混进了 HTML，切到行号之外了：');
  console.error(embedCss.slice(0, 200));
  process.exit(1);
}

const outCss = [
  '/* 自动生成：node _qa/build-monitor-live.mjs —— 不要手改 */',
  '/* 来源 monitor-core.css，全部选择器已收进 #monLive 作用域 */',
  scopeCss(embedCss, SCOPE),
  scopeCss(fs.readFileSync(SRC_CSS, 'utf8'), SCOPE),
].join('\n');

const outJs = [
  '/* 自动生成：node _qa/build-monitor-live.mjs */',
  '/* 来源 monitor-core.js，已打作用域补丁（见文件头部注释列表） */',
  js,
].join('\n');

const outHtml = [
  '<!-- 自动生成：node _qa/build-monitor-live.mjs —— 不要手改 -->',
  parts.sprite,
  parts.topBits,
  parts.live,
  parts.watermark,
  parts.scrim,
  parts.drawers,
  parts.toasts,
  parts.flash,
].join('\n');

/* ---------------- 大区块标题：插进模板，由排版 CSS 摆成整行 ---------------- */

const head = (cls, no, title, sub) =>
  `<div class="lm-head ${cls}"><i>SECTION ${no}</i><b>${title}</b>` +
  `<span class="lm-tip" title="${sub}" aria-label="${sub}">?</span></div>`;

const HEADS = [
  ['<article class="card stream-card" id="streamCard">', head('h1', '01', '实时画面与判定', '本机画面回环 · 本帧综合结论')],
  ['<article class="card chart-card">', head('h2', '02', '伪造分趋势', 'EMA 平滑分与单帧 p_fake 的 60 秒曲线')],
  ['<article class="card quality-card" id="qualityCard">', head('h3', '03', '证据细项', '画面质量、语音通道、会话与复核角标逐项展开')],
  ['<div class="live-bottom">', head('h4', '04', '运行状态', '链路指标与最近事件')],
];

let html = outHtml;
for (const [anchor, mark] of HEADS) {
  if (!html.includes(anchor)) {
    console.error(`!! 模板里找不到锚点：${anchor}`);
    process.exit(1);
  }
  html = html.split(anchor).join(mark + '\n' + anchor);
}

fs.writeFileSync(path.join(WEB, 'monitor-live.css'), outCss, 'utf8');
fs.writeFileSync(path.join(WEB, 'monitor-live.js'), outJs, 'utf8');

/* ---------------- 版本戳（2026-12-11，2号 要求） ----------------
   Electron 的 loadFile 会把 css/js 缓存在 userData 里，改完不换戳，壳里跑的还是旧文件。
   这里统一打一个戳：index.html 的全部 ?v=… 与 route-settings.js 注入 monitor-live.js 的那处
   用同一个值。同一分钟内重复构建 → 同一个戳，不会制造无意义的 diff。 */
const STAMP = (() => {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`;
})();

{
  const RS = path.join(WEB, 'js', 'route-settings.js');
  let rs = fs.readFileSync(RS, 'utf8');
  const before = rs;
  rs = rs.replace(/(monitor-live\.js\?v=)[\w.\-]+/g, `$1${STAMP}`);
  if (rs !== before) {
    fs.writeFileSync(RS, rs, 'utf8');
    console.log(`ok    版本戳写进 route-settings.js：${STAMP}`);
  } else if (!before.includes('monitor-live.js?v=')) {
    console.error('!! route-settings.js 里找不到 monitor-live.js?v= 的注入点，版本戳没打上');
    process.exit(1);
  }
}

/* ---------------- 回填 index.html 里的 <template> ---------------- */

const IDX = path.join(WEB, 'index.html');
const BEGIN = '<!-- MON-LIVE-TEMPLATE:BEGIN 由 _qa/build-monitor-live.mjs 生成，勿手改 -->';
const END = '<!-- MON-LIVE-TEMPLATE:END -->';

/** 把一段 monitor 页面包成外壳可克隆的 <template> */
function makeTemplate(tplId, hostId, fragment) {
  // 这三个页面源码里带 hidden，搬进外壳必须去掉，否则整段空白
  const body = fragment.replace(/(<section[^>]*?)\s+hidden(?=[\s>])/g, '$1');
  return [
    `<template id="${tplId}">`,
    `<div id="${hostId}" class="content" data-monitor>`,
    body,
    '</div>',
    '</template>',
  ].join('\n');
}

const tplBlock = [
  BEGIN,
  makeTemplate('tplLiveMonitor', 'monLive', html),
  makeTemplate('tplMonStats', 'monStats', parts.stats),
  makeTemplate('tplMonHistory', 'monHistory', parts.history),
  makeTemplate('tplMonQa', 'monQa', parts.qa),
  END,
].join('\n');

let idxHtml = fs.readFileSync(IDX, 'utf8');

// 先摘掉旧位置的标记块（位置会变，靠标记自定位）
const b = idxHtml.indexOf(BEGIN);
const e = idxHtml.indexOf(END);
const oldBlock = b >= 0 && e >= 0 ? idxHtml.slice(b, e + END.length) : '';
if (b >= 0 && e >= 0) {
  let tail = e + END.length;
  // 顺手吃掉标记块后面的那一个换行，否则每跑一次就多空一行（上次实测每次 +1 字节）
  if (idxHtml[tail] === '\r') tail += 1;
  if (idxHtml[tail] === '\n') tail += 1;
  idxHtml = idxHtml.slice(0, b) + idxHtml.slice(tail);
}

/* index.html 里的模板经过人工改写（区块标题的间距、几处文案），重跑本脚本会把它
   冲回生成态 —— 之前踩过一次，整个监控页的标题和副标题都退回去了。所以默认不覆盖：
   只有显式 --write-index 才回填，其余情况只报告差异。 */
if (oldBlock && oldBlock !== tplBlock && !process.argv.includes('--write-index')) {
  console.log('----');
  console.log(`index.html 里的模板与本脚本生成的不一致（现有 ${oldBlock.length} 字，生成 ${tplBlock.length} 字）`);
  console.log('已跳过回填。确认要以生成版覆盖，重跑时加 --write-index。');
  console.log('（人工改写请看 _qa/README 里"模板手改过就别再跑构建"那条）');
  process.exit(0);
}

// 必须插在 route-settings.js 之前：它是同步脚本，加载即建页面。
// 注意 src 可能带缓存戳（`js/route-settings.js?v=20261211c`），所以按前缀找，不写死整串。
const anchorRe = /<script\s+src="js\/route-settings\.js[^"]*"\s*><\/script>/;
const anchorMatch = idxHtml.match(anchorRe);
const at = anchorMatch ? anchorMatch.index : -1;
if (at < 0 || at === undefined) {
  console.error('!! index.html 里找不到 js/route-settings.js 的 <script>，模板未回填');
  process.exit(1);
}
idxHtml = idxHtml.slice(0, at) + tplBlock + '\n' + idxHtml.slice(at);

// 统一版本戳：所有本地资源的 ?v=… 都换成这次的 STAMP（外链不动）
{
  const before = idxHtml;
  idxHtml = idxHtml.replace(/(\?v=)[\w.\-]+/g, `$1${STAMP}`);
  const hits = (before.match(/\?v=/g) || []).length;
  if (hits && idxHtml === before) console.log(`ok    index.html 版本戳已是 ${STAMP}`);
  else if (hits) console.log(`ok    index.html 打了 ${hits} 处版本戳：${STAMP}`);
}

fs.writeFileSync(IDX, idxHtml, 'utf8');

/* 写完再验一遍：四个模板必须一个不少、各自装的是自己的页面。
   2026-12-09 17:1x 就是因为切片错位，tplMonHistory 静默消失，页面变成
   「这一段还没接上」，而构建照样打了一串 ok。 */
{
  const expect = [
    ['tplLiveMonitor', 'view-live'],
    ['tplMonStats', 'view-stats'],
    ['tplMonHistory', 'view-history'],
    ['tplMonQa', 'view-qa'],
  ];
  const problems = [];
  for (const [tplId, viewId] of expect) {
    const re = new RegExp(`<template id="${tplId}">([\\s\\S]*?)</template>`);
    const m = idxHtml.match(re);
    if (!m) problems.push(`缺 ${tplId}`);
    else if (!m[1].includes(`id="${viewId}"`)) problems.push(`${tplId} 里没有 ${viewId}`);
  }
  if ((idxHtml.match(/<template id="tpl/g) || []).length !== expect.length) {
    problems.push('模板数量不对（应为 4 个）');
  }
  // 片段里不该出现别人的骨架；顺带挡一下"切到下一个页面开头"这种错位
  if (/<section class="view"[\s\S]*?<section class="view"/.test(
    (idxHtml.match(/<template id="tplMonStats">([\s\S]*?)<\/template>/) || [, ''])[1])) {
    problems.push('tplMonStats 里嵌了第二个 <section>');
  }
  if (problems.length) {
    console.error('!! 模板自检失败：' + problems.join('；'));
    process.exit(1);
  }
  console.log('ok    四个模板齐全且各归各位');
}

console.log(patches.join('\n'));
console.log('---');
console.log('css', outCss.length, 'js', outJs.length, 'html', outHtml.length, 'index', idxHtml.length);

