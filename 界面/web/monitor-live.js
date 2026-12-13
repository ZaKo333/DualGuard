/* 自动生成：node _qa/build-monitor-live.mjs */
/* 来源 monitor-core.js，已打作用域补丁（见文件头部注释列表） */
/* 声影鉴真 SV02 · 监控台脚本（自 monitor.html L2881–9291 抽取） */
(function () {
'use strict';

/* ==========================================================================
 * 01 · 核心：工具 / 配置 / 状态 / REST / 轮询 / WS / 顶部状态
 * ========================================================================== */

const DASH = '——';
/* [monitor-live] 四个页面分别住在 #monLive/#monStats/#monHistory/#monQa，选择器按顺序在它们里面找 */
const MON_IDS = ['monLive', 'monStats', 'monHistory', 'monQa'];
const MON_ROOTS = () => {
  const out = [];
  for (const id of MON_IDS) { const n = document.getElementById(id); if (n) out.push(n); }
  return out.length ? out : [document];
};
const $ = (sel, root) => {
  if (root) return root.querySelector(sel);
  for (const r of MON_ROOTS()) { const n = r.querySelector(sel); if (n) return n; }
  return null;
};
const $$ = (sel, root) => {
  if (root) return Array.from(root.querySelectorAll(sel));
  const acc = [];
  for (const r of MON_ROOTS()) { for (const n of r.querySelectorAll(sel)) acc.push(n); }
  return acc;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function isNum(v) {
  return v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
}

function fmt(v, digits = 2) {
  if (!isNum(v)) return DASH;
  return Number(v).toFixed(digits);
}

function fmtInt(v) {
  if (!isNum(v)) return DASH;
  return String(Math.round(Number(v)));
}

function fmtPct(v, digits = 0) {
  if (!isNum(v)) return DASH;
  return `${(Number(v) * 100).toFixed(digits)}%`;
}

function fmtMs(v) {
  if (!isNum(v)) return DASH;
  return `${Number(v).toFixed(1)} ms`;
}

function fmtKbps(v) {
  if (!isNum(v)) return DASH;
  const n = Number(v);
  return n >= 1000 ? `${(n / 1000).toFixed(2)} Mbps` : `${n.toFixed(0)} kbps`;
}

function fmtDuration(seconds) {
  if (!isNum(seconds)) return DASH;
  const total = Math.max(0, Math.round(Number(seconds)));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function fmtUptime(seconds) {
  if (!isNum(seconds)) return DASH;
  const total = Math.round(Number(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h} 小时 ${m} 分`;
  if (m > 0) return `${m} 分 ${s} 秒`;
  return `${s} 秒`;
}

function fmtClock(ts) {
  if (!isNum(ts)) return DASH;
  const d = new Date(Number(ts));
  const p = (n, w = 2) => String(n).padStart(w, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}

function fmtHm(ts) {
  if (!isNum(ts)) return DASH;
  const d = new Date(Number(ts));
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
}

function fmtDay(ts) {
  const d = ts ? new Date(ts) : new Date();
  const week = ['日', '一', '二', '三', '四', '五', '六'][d.getDay()];
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} 周${week}`;
}

function sidShort(sid, max = 16) {
  if (!sid) return DASH;
  const s = String(sid);
  return s.length > max ? `${s.slice(0, Math.max(4, max - 6))}…${s.slice(-4)}` : s;
}

function relTime(ts) {
  if (!isNum(ts)) return DASH;
  const diff = Math.max(0, Date.now() - Number(ts));
  if (diff < 1500) return '刚刚';
  if (diff < 60000) return `${Math.round(diff / 1000)}s 前`;
  if (diff < 3600000) return `${Math.round(diff / 60000)}m 前`;
  return `${Math.round(diff / 3600000)}h 前`;
}

function setText(el, value) {
  if (el) el.textContent = value === null || value === undefined || value === '' ? DASH : String(value);
}

function setDash(el, isDash) {
  if (el) el.classList.toggle('is-dash', !!isDash);
}

function safeStorageGet(key, fallback = null) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function safeStorageSet(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
}

function hostLabel(base) {
  if (!base) return location.host || '同源';
  try { return new URL(base).host; } catch { return base; }
}

function redactUrl(url) {
  return String(url).replace(/([?&]token=)[^&]*/i, '$1***');
}

/* ---------- 配置 ---------- */
const CFG_KEY = 'sv02.console.cfg.v1';
const LK_KEY = 'sv02.console.lxkey';
const DEFAULT_CFG = {
  base: '',
  token: 'dev-token',
  sid: '',
  pollMs: 2000,
  ws: true,
  demo: false,
  livenessBase: '',            // 空 = 同源后端 /api/liveness/*（密钥留在服务端）
  framesFormat: 'dataurl',
  lxMock: false,               // 演示模式默认关；打开也只演示界面，不产生核验结论
};

let cfg = Object.assign({}, DEFAULT_CFG, safeStorageGet(CFG_KEY, {}));
// 2026-12-04 迁移：旧版把「模拟流程」默认打开，于是没开摄像头也能点出「通过」。
// 这里强制关一次（之后用户自己再打开仍生效，但演示模式不再产生核验结论）。
// 同一次迁移把旧的 livenessBase=http://127.0.0.1:8090 清掉：8090 是上一版独立
// 活体服务，现在已改为同源后端 /api/liveness/*；留着它会导致 "Failed to fetch"。
try {
  const MIG = 'sv02.console.lxmigrated.v1';
  const LVMIG = 'sv02.console.lvmigrated.v1';
  const stored = safeStorageGet(CFG_KEY, null);
  if (stored && stored.lxMock === true && localStorage.getItem(MIG) !== '1') {
    cfg.lxMock = false;
    safeStorageSet(CFG_KEY, cfg);
  }
  localStorage.setItem(MIG, '1');
  if (stored && /^https?:\/\/(127\.0\.0\.1|localhost):8090\/?$/i.test(String(stored.livenessBase || ''))
      && localStorage.getItem(LVMIG) !== '1') {
    cfg.livenessBase = '';
    safeStorageSet(CFG_KEY, cfg);
  }
  localStorage.setItem(LVMIG, '1');
} catch { /* ignore */ }
let lxKey = '';
try { lxKey = sessionStorage.getItem(LK_KEY) || ''; } catch { /* ignore */ }

function saveCfg() {
  safeStorageSet(CFG_KEY, cfg);
  try {
    if (lxKey) sessionStorage.setItem(LK_KEY, lxKey);
    else sessionStorage.removeItem(LK_KEY);
  } catch { /* ignore */ }
}

/* ---------- 状态 ---------- */
const S = {
  route: 'live',
  health: null,
  healthAt: 0,
  healthErr: null,
  healthFails: 0,
  healthMs: null,
  modelInfo: null,
  modelAt: 0,
  modelErr: null,
  sessions: { live: [], recent: [], at: 0 },
  sessionsErr: null,
  frames: new Map(),
  frameGen: new Map(),
  series: new Map(),
  prevState: new Map(),
  lastRound: new Map(),
  lastRecheck: new Map(),
  selectedSid: null,
  events: [],
  eventsExpanded: false,
  ws: {
    sock: null,
    state: 'idle',
    code: null,
    attempts: 0,
    everOpen: false,
    degraded: false,
    authError: false,
    manual: false,
    lastAt: 0,
    protocol: null,
    generation: 0,
    log: [],
    startedAt: 0,
    hello: null,
  },
  net: { apiBase: null, cors: false, lastError: null, lastOkAt: 0, directFallback: false },
  serverDemo: false,
  frameError: null,
  bannersSig: '',
  drawer: null,
  alertSid: null,
  debugTab: 'frame',
  chart: { hoverX: null, geom: null, raf: 0 },
  selfcheck: { running: false, rows: {}, at: 0 },
  demo: { on: false, timer: null, t0: 0, seq: 0, round: 0, sessions: [], lastCycle: new Map(), ema: new Map() },
  lx: {
    running: false, stream: null, challenge: null, actions: [], idx: 0,
    results: [], guidance: null, retryResolve: null, cancel: null,
    mockFail: false, mockGuidance: false, startedAt: 0, timer: null,
    framesSent: 0,
    lastSegment: null,
    armed: false, phase: 'idle', trigger: null, lastTriggerAt: 0, result: null,
  },
  stream: { src: 'camera', stream: null, state: 'idle', startedAt: 0, frames: 0, meter: null, raf: 0, track: null },
};

const DEMO_SIDS = ['a1b2c3', 'd4e5f6'];

/* ---------- 小部件 ---------- */
const ICONS = {
  info: 'i-info', warn: 'i-alert', danger: 'i-alert', ok: 'i-check',
  alert: 'i-alert', system: 'i-system', cx: 'i-info',
};

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function badge(text, cls = 'badge-neutral', title = '') {
  const b = el('span', `badge ${cls}`, text);
  if (title) b.title = title;
  return b;
}

function chip(text, cls = 'chip-quiet', title = '') {
  const c = el('span', `chip ${cls}`);
  c.append(el('span', 'dot'), el('span', '', text));
  if (title) c.title = title;
  return c;
}

function renderChips(container, items) {
  if (!container) return;
  container.replaceChildren();
  if (!items || !items.length) return;
  for (const item of items) {
    if (!item) continue;
    if (item.dot) container.append(chip(item.text, item.cls, item.title));
    else container.append(badge(item.text, `badge-${item.tone || 'neutral'}`, item.title));
  }
}

/* ---------- REST ---------- */
class ApiError extends Error {
  constructor(message, status = 0, path = '') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.path = path;
  }
}

// 只留 origin：svc/base 里混进 query 会让 `base + '/api/xxx'` 变成
// `http://127.0.0.1:8000/?bg=desktop/api/xxx` —— 打到 POST /，服务端回 405（12-11 踩过）。
function stripBase(s) {
  return String(s || '').trim().split('#')[0].split('?')[0].replace(/\/+$/, '');
}

function effectiveBase() {
  if (cfg.base && cfg.base.trim()) return stripBase(cfg.base);
  if (S.net.apiBase !== null) return stripBase(S.net.apiBase);
  if (location.protocol === 'file:') return 'http://127.0.0.1:8000';
  return location.origin;
}

function urlJoin(path) {
  let base = effectiveBase();
  // effectiveBase() 在同源探测成功时会给空串（表示走相对路径）。但页面是
  // file:// 载入的，空串会拼出 file:///api/... —— fetch 直接 Failed to fetch
  // （12-11 防骗知识库就是这样「未接入」的）。file: 下必须补成绝对地址。
  if (!base) {
    base = location.protocol === 'file:' ? 'http://127.0.0.1:8000' : location.origin;
  }
  return base.replace(/\/+$/, '') + path;
}

async function probeUrl(url, timeout = 2200) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const res = await fetch(url, { signal: ctrl.signal, cache: 'no-store', headers: { Accept: 'application/json' } });
    return res;
  } finally {
    clearTimeout(timer);
  }
}

async function resolveBase() {
  if (cfg.base && cfg.base.trim()) {
    S.net.apiBase = cfg.base.trim().replace(/\/+$/, '');
    return;
  }
  if (location.protocol === 'file:') {
    S.net.apiBase = 'http://127.0.0.1:8000';
    return;
  }
  // 先试同源（serve.py 代理 / 直接由服务端托管）
  try {
    const res = await probeUrl(`${location.origin}/healthz`, 1600);
    if (res.ok) {
      S.net.apiBase = '';
      S.net.directFallback = false;
      return;
    }
  } catch { /* try fallback */ }
  S.net.apiBase = location.port === '8000' ? '' : 'http://127.0.0.1:8000';
  S.net.directFallback = S.net.apiBase !== '';
}

/* 冷启动那几个口子（/healthz、/api/model-info）实测要 2.5 秒上下，
 * 而首屏会并发打七八个请求，4~5 秒的超时不够用 —— 表现就是两条红横幅
 * 「会话列表拉取失败」和「/api/model-info 未加载」，但紧接着又自己好了。
 * 这里统一放宽到 8 秒，并对超时/网络错误各重试一次（4xx 是契约问题，不重试）。
 */
async function getJSONRetry(path, timeout = 8000, tries = 2) {
  let lastErr = null;
  for (let i = 0; i < tries; i += 1) {
    try {
      return await getJSON(path, timeout);
    } catch (err) {
      lastErr = err;
      if (err instanceof ApiError && err.status >= 400 && err.status < 500) break;
      if (i < tries - 1) await new Promise((r) => setTimeout(r, 600));
    }
  }
  throw lastErr;
}

async function getJSON(path, timeout = 4500) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  const started = performance.now();
  try {
    const res = await fetch(urlJoin(path), {
      signal: ctrl.signal,
      cache: 'no-store',
      headers: cfg.token
        ? { Accept: 'application/json', Authorization: `Bearer ${cfg.token}` }
        : { Accept: 'application/json' },
    });
    if (!res.ok) throw new ApiError(`HTTP ${res.status}`, res.status, path);
    const data = await res.json();
    S.net.cors = false;
    S.net.lastOkAt = Date.now();
    return { data, ms: Math.round(performance.now() - started) };
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err && err.name === 'AbortError') throw new ApiError('请求超时', 0, path);
    if (err instanceof TypeError) {
      S.net.cors = true;
      throw new ApiError('网络不可达或被 CORS 拦截', 0, path);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/* ---------- 轮询 ---------- */
let healthTimer = null;
let sessionsTimer = null;

function stopPolling() {
  if (healthTimer) clearTimeout(healthTimer);
  if (sessionsTimer) clearTimeout(sessionsTimer);
  healthTimer = null;
  sessionsTimer = null;
}

function startPolling() {
  stopPolling();
  const loopHealth = async () => {
    if (!document.hidden && !cfg.demo) await refreshHealth();
    healthTimer = setTimeout(loopHealth, 10000);
  };
  const loopSessions = async () => {
    if (!document.hidden && !cfg.demo) await refreshSessions();
    sessionsTimer = setTimeout(loopSessions, clamp(Number(cfg.pollMs) || 2000, 500, 30000));
  };
  healthTimer = setTimeout(loopHealth, 10000);
  sessionsTimer = setTimeout(loopSessions, clamp(Number(cfg.pollMs) || 2000, 500, 30000));
}

async function refreshHealth() {
  if (cfg.demo) return;
  try {
    // 冷启动实测 1.7~2.6 秒：超时放宽到 8 秒并重试一次，避免首屏误报离线
    const { data, ms } = await getJSONRetry('/healthz', 8000, 2);
    S.health = data || null;
    S.healthAt = Date.now();
    S.healthErr = null;
    S.healthFails = 0;
    S.healthMs = ms;
  } catch (err) {
    S.healthErr = err.message;
    S.healthFails = (S.healthFails || 0) + 1;
    if (S.healthFails >= 2) S.health = null;
    S.net.lastError = err.message;
  }
  renderStatus();
  renderBanners();
  if (S.route === 'system') renderSystem();
  renderLive();
  // 活体徽章/按钮是否可用取决于 /healthz 的 liveness_available，健康探测后同步一次
  try { syncLivenessUi(); } catch { /* ignore */ }
}

// 重降级（grade2）占比：接口给了就直接用，没给就用 grades 现算。
// 三档全零或没有 grades → null（表格显示「—」，不画 0%）。
function heavyFromGrades(grades, given) {
  if (given !== undefined && given !== null && isFinite(Number(given))) return Number(given);
  if (!grades || typeof grades !== 'object') return null;
  const g0 = Number(grades[0] ?? grades['0']) || 0;
  const g1 = Number(grades[1] ?? grades['1']) || 0;
  const g2 = Number(grades[2] ?? grades['2']) || 0;
  const total = g0 + g1 + g2;
  return total > 0 ? g2 / total : null;
}

// 进程内的 /api/sessions.recent 重启即空，而落盘账本 stats_ledger.jsonl 里还有记录。
// 账本只有一行摘要（没有逐帧分数、没有画质分级），所以这里只搬能对得上的字段，
// 对不上的留给表格自己显示「—」，不拿 0 冒充。
function ledgerToRecent(it) {
  if (!it || typeof it !== 'object') return null;
  const dur = Number(it.duration_s);
  const frames = Number(it.face_frames);
  return {
    sid: it.sid,
    ended_at: it.ended_at || null,
    duration_s: Number.isFinite(dur) ? dur : null,
    face_fps: Number.isFinite(dur) && dur > 0 && Number.isFinite(frames) ? frames / dur : null,
    face_frames: Number.isFinite(frames) ? frames : null,
    level: it.level || null,
    p: it.p == null ? null : Number(it.p),
    generated: it.generated == null ? null : it.generated,
    first_alarm_ms: it.first_alarm_ms == null ? null : it.first_alarm_ms,
    // 1号 14:31 起账本多了画质分级：grades{0,1,2} 与 degraded_ratio(0~1)。
    // 老行没有这两个键，保持 undefined/null，表格自己显示「—」，不画 0%。
    grades: it.grades && typeof it.grades === 'object' ? it.grades : null,
    degraded_ratio: it.degraded_ratio == null ? null : Number(it.degraded_ratio),
    // 1号 17:16：看板只显示 heavy_ratio（grade2 占比），degraded_ratio 留给旧代码。
    // 账本里目前没这个键，就用 grades 现算；算不出来保持 null。
    heavy_ratio: heavyFromGrades(it.grades, it.heavy_ratio),
    // 1号 17:5x 起账本带 reason / gen_calls / gen_gate_noface / patch_px_median /
    // no_face_upstream —— 抽屉里的「为什么是这个结论」全靠这几个，别在这里丢掉。
    reason: it.reason || null,
    gen_calls: it.gen_calls == null ? null : Number(it.gen_calls),
    gen_gate_noface: it.gen_gate_noface == null ? null : Number(it.gen_gate_noface),
    patch_px_median: it.patch_px_median == null ? null : Number(it.patch_px_median),
    no_face_upstream: it.no_face_upstream == null ? null : Number(it.no_face_upstream),
    // 1号 18:00 起又拆了一批：上游「检到了但太小」和无结论帧数分开记。
    no_face_upstream_tiny: it.no_face_upstream_tiny == null ? null : Number(it.no_face_upstream_tiny),
    faces_no_result: it.faces_no_result == null ? null : Number(it.faces_no_result),
    small_face_frames: it.small_face_frames == null ? null : Number(it.small_face_frames),
    mild_ratio: it.mild_ratio == null ? null : Number(it.mild_ratio),
    from_ledger: true
  };
}

async function refreshSessions() {
  if (cfg.demo) return;
  // 2026-12-11：/api/sessions 在采集高潮期实测要 3.9–9.9 秒，而这条轮询每 2 秒一枪。
  // 不挡一把就会叠成一串在飞的请求（越慢越叠），所以：上一枪没回来就跳过这一枪；
  // 超时从 8 秒放宽到 12 秒、只打一枪（失败靠 2 秒轮询自己再来，不在这里重试）。
  if (S.sessBusy) return;
  S.sessBusy = true;
  try {
    const { data } = await getJSONRetry('/api/sessions', 12000, 1);
    const live = Array.isArray(data?.live) ? data.live : [];
    let recent = Array.isArray(data?.recent) ? data.recent : [];
    if (!recent.length) {
      // 账本兜底：/api/stats/sessions 免令牌，和 /api/stats 同一份数据、同一个窗口
      try {
        const { data: led } = await getJSONRetry('/api/stats/sessions?limit=10', 15000, 3);
        const items = Array.isArray(led?.items) ? led.items : [];
        recent = items.map(ledgerToRecent).filter(Boolean);
        // note 是给排障看的字段说明，抽屉里要用全文（面板那边只留首句）
        if (led && led.note) S.ledgerNote = String(led.note);
      } catch { /* 账本接口没上线就保持空态，不报错 */ }
    }
    S.sessions = { live, recent, at: Date.now() };
    S.sessionsErr = null;
    ensureSelection();
    mergeSyntheticSessions();
  } catch (err) {
    S.sessionsErr = err.message;
    S.net.lastError = err.message;
    S.sessRetry = (S.sessRetry || 0) + 1;
    if (S.sessRetry <= 30) {
      clearTimeout(S.sessTimer);
      S.sessTimer = setTimeout(() => { refreshSessions(); }, 2000);
    }
  } finally {
    S.sessBusy = false;
  }
  renderSessions();
  renderStatus();
  renderBanners();
  renderLive();
  renderMetrics();
  if (S.route === 'history') renderHistory();
}

async function refreshModelInfo(force = false) {
  if (cfg.demo) return;
  if (S.modelInfo && !force) return;
  try {
    const { data } = await getJSONRetry('/api/model-info', 8000, 2);
    S.modelInfo = data || null;
    S.modelAt = Date.now();
    S.modelErr = null;
  } catch (err) {
    S.modelErr = err.message;
    // 冷启动自愈：服务端比窗口晚几秒就绪时，别一直挂着「未加载」。
    // 每 2 秒重试一次，最多 30 次（约 1 分钟），成功后自动清横幅。
    // 不设次数上限：冷启动、服务重启、端口换号都能自己长回来。
    // 前 10 次（约 20 秒）每 2 秒一次，之后退到 5 秒一次，直到成功为止。
    S.modelRetry = (S.modelRetry || 0) + 1;
    const wait = S.modelRetry <= 10 ? 2000 : 5000;
    clearTimeout(S.modelTimer);
    S.modelTimer = setTimeout(() => { refreshModelInfo(true); }, wait);
  }
  if (!S.modelErr) {
    S.modelRetry = 0;
    clearTimeout(S.modelTimer);
  }
  renderStatus();
  renderBanners();
  renderLive();
  updateFusionUi();
  if (S.route === 'system') renderSystem();
}

async function refreshAll() {
  await refreshHealth();
  await refreshSessions();
  await refreshModelInfo(true);
  if (!cfg.demo && cfg.ws && !S.ws.sock) connectWS();
}

/* ---------- 会话辅助 ---------- */
function allSummaries() {
  return [...(S.sessions.live || []), ...(S.sessions.recent || [])];
}

function findSummary(sid) {
  return allSummaries().find((s) => s && s.sid === sid) || null;
}

function isRecentSid(sid) {
  return (S.sessions.recent || []).some((s) => s && s.sid === sid);
}

function isLiveSid(sid) {
  if ((S.sessions.live || []).some((s) => s && s.sid === sid)) return true;
  return S.frames.has(sid) && !isRecentSid(sid);
}

function liveSessions() {
  const out = [...(S.sessions.live || [])];
  for (const [sid, frame] of S.frames) {
    if (!frame || isRecentSid(sid)) continue;
    if (!out.some((s) => s && s.sid === sid)) out.push({ sid, _synthetic: true });
  }
  return out;
}

function mergeSyntheticSessions() {
  for (const [sid] of S.frames) {
    if (isRecentSid(sid)) continue;
    if (!S.sessions.live.some((s) => s && s.sid === sid)) {
      S.sessions.live.push({ sid, _synthetic: true });
    }
  }
}

/* 在线会话里"最值得看"的那一路：有人脸帧的优先，纯语音（桌宠监听）排最后。
 * 桌宠那路常常先起，直接取 live[0] 会把判定卡指到一路没有画面的会话上。
 */
function bestLiveSid() {
  const score = (s) => {
    if (!s) return -1;
    if ((Number(s.face_frames) || 0) > 0) return 2;
    if ((Number(s.audio_frames) || 0) > 0) return 0;
    return 1;
  };
  const best = liveSessions().slice().sort((a, b) => score(b) - score(a))[0];
  return best?.sid || null;
}

function ensureSelection() {
  const live = liveSessions();
  const cur = live.find((s) => s && s.sid === S.selectedSid) || null;
  // 用户手点过的会话不抢（右上角会话下拉选谁就是谁）
  if (S.userPicked) return;
  if (!cur) {
    if (S.selectedSid && isRecentSid(S.selectedSid)) return; // 已结束的历史会话，保持不动
    const best = bestLiveSid();
    if (best) S.selectedSid = best;
    return;
  }
  if ((Number(cur.face_frames) || 0) > 0) return; // 当前这路本来就有画面
  // 当前这路没画面（例如桌宠那条纯语音会话），而另一路有人脸帧 —— 跟过去。
  // 否则判定卡会一直念「还没有收到画面帧 —— 采集端没连上只读通道」，
  // 但屏幕上明明有人在开会。
  const best = bestLiveSid();
  if (!best || best === S.selectedSid) return;
  const b = live.find((s) => s && s.sid === best);
  if (b && (Number(b.face_frames) || 0) > 0) S.selectedSid = best;
}

function selectSid(sid) {
  if (!sid) return;
  S.selectedSid = sid;
  S.userPicked = true; // 用户手点过，之后不再自动跟到别的会话
  renderSessions();
  renderLive();
  renderMetrics();
  renderChart();
  renderDebug();
}

/* ---------- WS ---------- */
function wsUrl() {
  const base = effectiveBase() || location.origin;
  let u;
  try { u = new URL(base); } catch { u = new URL(location.origin); }
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  u.pathname = '/ws/view';
  const q = new URLSearchParams();
  if (cfg.token) q.set('token', cfg.token);
  if (cfg.sid) q.set('sid', cfg.sid);
  u.search = q.toString();
  return u.toString();
}

function wsLog(text) {
  S.ws.log.unshift({ t: Date.now(), text });
  if (S.ws.log.length > 80) S.ws.log.length = 80;
  if (S.drawer === '#debugDrawer' || (S.drawer && S.drawer.id === 'debugDrawer')) renderDebugWs();
}

function closeWS(manual = false) {
  S.ws.manual = manual;
  if (S.ws.sock) {
    try { S.ws.sock.close(1000, 'client close'); } catch { /* ignore */ }
    S.ws.sock = null;
  }
  if (manual) {
    S.ws.state = 'idle';
    renderStatus();
  }
}

let wsReconnectTimer = null;

function scheduleReconnect(delay) {
  if (wsReconnectTimer) clearTimeout(wsReconnectTimer);
  wsReconnectTimer = setTimeout(() => {
    wsReconnectTimer = null;
    if (!cfg.demo && cfg.ws && !S.ws.authError) connectWS();
  }, delay);
}

function connectWS() {
  if (cfg.demo || !cfg.ws) return;
  if (S.ws.sock) closeWS(true);
  if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
  S.ws.state = 'connecting';
  S.ws.authError = false;
  S.ws.manual = false;
  wsLog(`连接 ${redactUrl(wsUrl())}`);
  renderStatus();
  renderBanners();

  let sock;
  try {
    sock = new WebSocket(wsUrl());
  } catch (err) {
    S.ws.state = 'closed';
    S.ws.degraded = true;
    wsLog(`WebSocket 构造失败：${err.message}`);
    scheduleReconnect(8000);
    renderStatus();
    renderBanners();
    return;
  }
  S.ws.sock = sock;
  S.ws.startedAt = Date.now();

  const openTimer = setTimeout(() => {
    if (sock.readyState === WebSocket.CONNECTING) {
      wsLog('握手超时，主动关闭');
      try { sock.close(4000, 'handshake timeout'); } catch { /* ignore */ }
    }
  }, 3000);

  sock.onopen = () => {
    clearTimeout(openTimer);
    if (S.ws.sock !== sock) { try { sock.close(); } catch { /* ignore */ } return; }
    S.ws.state = 'open';
    S.ws.attempts = 0;
    S.ws.everOpen = true;
    S.ws.degraded = false;
    S.ws.code = null;
    S.ws.lastAt = Date.now();
    S.ws.generation += 1;
    wsLog(`WS open (generation=${S.ws.generation})`);
    pushEvent('ok', '只读结果流已连接');
    renderStatus();
    renderBanners();
    renderLive();
    if (S.route === 'system') renderSystem();
  };

  sock.onmessage = (event) => {
    if (S.ws.sock !== sock) return;
    S.ws.lastAt = Date.now();
    if (typeof event.data === 'string') handleWsText(event.data);
    else if (event.data instanceof Blob) {
      event.data.text().then(handleWsText).catch(() => wsLog('二进制消息解析失败'));
    } else {
      wsLog('未知下行类型');
    }
  };

  sock.onerror = () => { if (S.ws.sock === sock) wsLog('WS error 事件'); };

  sock.onclose = (event) => {
    clearTimeout(openTimer);
    if (S.ws.sock !== sock) return; // 旧连接迟到的事件不处理
    S.ws.sock = null;
    if (S.ws.manual) {
      S.ws.state = 'idle';
      renderStatus();
      return;
    }
    S.ws.state = 'closed';
    S.ws.code = event.code;
    S.ws.lastAt = Date.now();
    wsLog(`WS close code=${event.code} reason=${event.reason || '(空)'}`);
    handleWsClose(event.code);
  };
}

function handleWsClose(code) {
  if (code === 4401) {
    S.ws.authError = true;
    S.ws.state = 'error';
    S.ws.degraded = true;
    pushEvent('alert', '只读通道 token 无效（4401），已停止重连');
    toast('实时流鉴权失败：token 无效（4401）。请到「连接设置」检查 token。', 'danger');
    renderStatus();
    renderBanners();
    renderLive();
    return;
  }
  if (code === 4429) {
    S.ws.degraded = true;
    S.ws.attempts += 1;
    pushEvent('warn', '只读连接数超限（4429），8 秒后重试');
    toast('只读连接数超限（4429），已退化为轮询，8 秒后自动重试', 'warn', 6000);
    scheduleReconnect(8000);
    renderStatus();
    renderBanners();
    return;
  }
  if (code === 1011) {
    S.ws.degraded = true;
    S.ws.attempts += 1;
    pushEvent('warn', '实时通道内部错误（1011），已退化为轮询');
    toast('实时通道内部错误（1011），已退化为轮询，12 秒后重试', 'warn', 6000);
    scheduleReconnect(12000);
    renderStatus();
    renderBanners();
    return;
  }

  S.ws.attempts += 1;
  if (!S.ws.everOpen && S.ws.attempts >= 3) {
    if (!S.ws.degraded) {
      S.ws.degraded = true;
      pushEvent('warn', '/ws/view 未接入，已退化为 /api/sessions 轮询');
    }
    scheduleReconnect(5000);
  } else if (!S.ws.everOpen) {
    scheduleReconnect(Math.min(6000, 1000 * S.ws.attempts));
  } else {
    S.ws.degraded = true;
    scheduleReconnect(Math.min(15000, 1200 * Math.pow(2, Math.min(4, S.ws.attempts))));
  }
  renderStatus();
  renderBanners();
  renderLive();
}

function handleWsText(text) {
  let msg;
  try { msg = JSON.parse(text); } catch { wsLog('下行不是 JSON，已忽略'); return; }
  if (!msg || typeof msg !== 'object') return;
  switch (msg.type) {
    case 'hello':
    // 实时流一连上就补取一次模型参数：断线期间服务端可能才起来（2026-12-10）。
    if (!S.modelInfo) { try { refreshModelInfo(true); } catch { /* ignore */ } }
      S.ws.protocol = msg.protocol || S.ws.protocol;
      S.ws.hello = msg;
      S.serverDemo = !!msg.demo;
      wsLog(`hello protocol=${msg.protocol || '?'} sids=${Array.isArray(msg.sids) ? msg.sids.join(',') : '?'} demo=${!!msg.demo}`);
      renderStatus();
      renderBanners();
      break;
    case 'frame':
      onFrame(msg);
      break;
    case 'session':
      onSessionEvent(msg);
      break;
    default:
      wsLog(`未知消息 type=${msg.type}`);
  }
}

function onSessionEvent(msg) {
  const sid = msg.sid;
  if (!sid) return;
  if (msg.event === 'open') {
    if (!S.sessions.live.some((s) => s.sid === sid)) {
      S.sessions.live.unshift(msg.summary && msg.summary.sid ? msg.summary : { sid });
    }
    pushEvent('ok', `会话 <b>${esc(sidShort(sid))}</b> 建立`);
    // 重新开始检测时是“先结束旧会话、再建新会话”：之前选中的是已结束的旧 sid，
    // 大卡会一直停在“会话已结束”。新会话一开就切过去。
    if (!S.selectedSid || !S.sessions.live.some((s) => s.sid === S.selectedSid)) {
      S.selectedSid = sid;
    }
  } else if (msg.event === 'close') {
    S.sessions.live = S.sessions.live.filter((s) => s.sid !== sid);
    const summary = msg.summary && msg.summary.sid ? msg.summary : (findSummary(sid) || { sid });
    if (!S.sessions.recent.some((s) => s.sid === sid)) S.sessions.recent.unshift(summary);
    S.sessions.recent = S.sessions.recent.slice(0, 10);
    pushEvent('info', `会话 <b>${esc(sidShort(sid))}</b> 结束`);
    // 结束的会话不再保留逐帧缓存，避免大卡继续渲染上一场的旧结论。
    S.frames.delete(sid);
    S.frameGen.delete(sid);
    if (S.selectedSid === sid) S.selectedSid = liveSessions()[0]?.sid || '';
  } else {
    wsLog(`未知 session event=${msg.event}`);
  }
  renderSessions();
  renderStatus();
  renderLive();
  renderMetrics();
  if (S.route === 'history') renderHistory();
}

/* 合并两路数据：只覆盖有值的字段，null / undefined 保留上一帧的值。 */
function mergeDefined(base, patch) {
  const out = { ...(base || {}) };
  if (patch && typeof patch === 'object') {
    for (const key of Object.keys(patch)) {
      const value = patch[key];
      if (value !== null && value !== undefined) out[key] = value;
    }
  }
  return out;
}

function onFrame(frame) {
  const sid = frame.sid;
  if (!sid) return;
  const prev = S.frames.get(sid);
  const sameGeneration = S.frameGen.get(sid) === S.ws.generation;
  if (prev && sameGeneration && isNum(prev.seq) && isNum(frame.seq) && Number(frame.seq) <= Number(prev.seq)) {
    return; // 同一连接 + 同一 sid 去重；跳号是正常丢帧，不拦
  }
  if (frame.error) {
    S.frameError = { text: String(frame.error), sid, t: frame.t };
    renderFrameError();
    pushEvent('warn', `服务端错误帧：${esc(String(frame.error).slice(0, 80))}`);
    renderLive();
    return;
  }
  if (S.frameError) {
    S.frameError = null;
    renderFrameError();
  }

  // 服务端每一帧只带"这一路"的新数据：人脸帧 face 完整、音频帧 face=null，
  // 音频帧里也只有一个 p_fake。整帧覆盖会让右侧面板每 100~250ms 在
  // “有分数 / 没分数”之间来回跳（画面质量、复核、语音通道卡片一起闪）。
  // 这里把新帧合并到上一帧上：新的一路覆盖旧值，缺的一路沿用最近一次结果。
  // 音频那一路的 null 也要跳过：人脸帧顺手带的 audio 只有 p_fake 且经常是 null，
  // 直接覆盖会把语音卡的分数在“有值/——”之间来回刷，卡片高度跟着跳 5px。
  frame = prev && sameGeneration
    ? {
        ...prev,
        ...frame,
        // face / fused 都是"完整快照"：整块替换，避免上一帧的 note/quality/chips
        // 残留（例如遮挡恢复后还挂着"连续 N 秒未检出人脸"）。
        face: frame.face ? frame.face : (prev.face || null),
        audio: mergeDefined(prev.audio, frame.audio),
        fused: frame.fused ? frame.fused : (prev.fused || null),
      }
    : frame;

  S.frames.set(sid, frame);
  S.frameGen.set(sid, S.ws.generation);
  if (frame.recheck && isNum(frame.recheck.round_id)) {
    const prevRecheck = S.lastRecheck.get(sid);
    if (!prevRecheck || Number(frame.recheck.round_id) >= Number(prevRecheck.round_id || 0)) {
      S.lastRecheck.set(sid, frame.recheck);
    }
  }
  if (!S.sessions.live.some((s) => s.sid === sid)) {
    S.sessions.live.push({ sid, _synthetic: true });
  }

  const fused = frame.fused;
  if (fused && isNum(fused.ema)) {
    const arr = S.series.get(sid) || [];
    arr.push({
      t: isNum(frame.t) ? Number(frame.t) : Date.now(),
      ema: Number(fused.ema),
      pf: frame.face && isNum(frame.face.p_fake) ? Number(frame.face.p_fake) : null,
    });
    while (arr.length > 240) arr.shift();
    S.series.set(sid, arr);
  }

  // 只在非 gated → gated 的跃迁弹一次；首帧不弹
  if (fused) {
    const prevState = S.prevState.get(sid);
    if (prevState !== undefined && prevState !== 'gated' && fused.state === 'gated') {
      showGateAlert(sid, frame);
    }
    S.prevState.set(sid, fused.state);
    // 最新后端新增的两条证据轴：命中/变化时各推一条事件（同一证据只推一次）。
    const prevFused = (sameGeneration && prev?.fused) || null;
    if (fused.generated_alert && !prevFused?.generated_alert) {
      const sc = isNum(fused.generated_alert.score) ? Number(fused.generated_alert.score).toFixed(2) : '?';
      pushEvent('alert', `会话 <b>${esc(sidShort(sid))}</b> 整脸生成判定头命中（score ${esc(sc)}，补丁 ${esc(String(fused.generated_alert.patch_px ?? '?'))}px），融合抬到「可疑」`);
      toast('整脸生成证据命中：这张脸不像自然图像，服务端已抬到「可疑」', 'danger', 6000);
    }
    if (fused.static_suspect && fused.static_suspect !== (prevFused?.static_suspect || null)) {
      pushEvent('warn', `会话 <b>${esc(sidShort(sid))}</b> L2 证据：${esc(String(fused.static_suspect))}`);
    }
    lxMaybeTrigger(sid, frame);
  }

  if (frame.recheck && isNum(frame.recheck.round_id)) {
    const round = Number(frame.recheck.round_id);
    const last = S.lastRound.get(sid);
    if (last !== round) {
      S.lastRound.set(sid, round);
      const v = frame.recheck.verdict;
      const label = v === 'ai' ? '复核判为 AI 合成' : v === 'human' ? '复核未发现伪造痕迹' : '复核结论不确定';
      pushEvent(v === 'ai' ? 'alert' : 'info', `会话 <b>${esc(sidShort(sid))}</b> 完成第 ${round} 轮复核：${label}`);
      flashRecheck();
    }
  }

  if (!S.selectedSid) S.selectedSid = sid;
  if (sid === S.selectedSid) {
    renderLive();
    renderMetrics();
    renderChart();
    renderDebug();
  }
  renderSessions();
  renderStatus();
  updateNavBadge();
}

/* ---------- 顶部/侧栏状态 ---------- */
function demoActive() {
  return !!(cfg.demo || S.serverDemo || S.modelInfo?.demo_scores);
}

function faceBackend() {
  if (cfg.demo) return 'plugin';
  return S.health?.face_backend || S.ws.hello?.face_backend || S.modelInfo?.face?.backend || null;
}

function wsLabel() {
  if (cfg.demo) return { text: '演示数据 · 本地', cls: 'chip-demo', dot: 'dot-cyan' };
  if (!cfg.ws) return { text: '实时流已关闭', cls: 'chip-quiet', dot: 'dot-idle' };
  switch (S.ws.state) {
    case 'open': return { text: '实时流已连接', cls: 'chip-cyan', dot: 'dot-live' };
    case 'connecting': return { text: '实时流连接中', cls: 'chip-quiet', dot: 'dot-cyan' };
    case 'error': return { text: '实时流鉴权失败', cls: 'chip-err', dot: 'dot-err' };
    default:
      if (S.ws.degraded || S.ws.attempts > 0) return { text: '轮询模式', cls: 'chip-warn', dot: 'dot-warn' };
      return { text: '实时流未连接', cls: 'chip-quiet', dot: 'dot-idle' };
  }
}

function renderStatus() {
  const ws = wsLabel();
  const serviceOk = !!S.health?.ok;
  // 上游降级 / detector 不是 yunet：这不是「在线」，是「在线但坏了」。
  const healthDeg = S.health && Array.isArray(S.health.degraded) ? S.health.degraded : [];
  const healthDet = S.health ? (S.health.front_detector || (S.health.front && S.health.front.detector) || '') : '';
  const healthBad = serviceOk && !cfg.demo && (healthDeg.length > 0 || (healthDet && String(healthDet).toLowerCase() !== 'yunet'));
  const serviceText = cfg.demo
    ? '演示服务'
    : healthBad
      ? (healthDeg.length ? `服务在线 · 上游降级 ${healthDeg.join('/')}` : `服务在线 · 检测器 ${healthDet}`)
      : serviceOk
      ? `服务在线 · ${S.health?.version || '0.2'}`
      : S.healthErr
        ? '服务离线'
        : '服务检测中';

  const chipService = $('#chipService');
  const chipServiceText = $('#chipServiceText');
  const chipStream = $('#chipStream');
  const chipStreamText = $('#chipStreamText');
  const chipModel = $('#chipModel');
  const chipModelText = $('#chipModelText');
  const chipDemo = $('#chipDemo');

  if (chipService) {
    chipService.className = `chip ${cfg.demo ? 'chip-demo' : healthBad ? 'chip-err' : serviceOk ? 'chip-ok' : S.healthErr ? 'chip-err' : 'chip-quiet'}`;
    chipService.title = healthBad
      ? (healthDeg.length
        ? `上游自报降级：${healthDeg.join(' / ')} —— 人脸链路不完整，结论可能不可信`
        : `上游 front.detector = ${healthDet}（应为 yunet）—— 人脸检测没走预期实现`)
      : '点击看服务详情';
    const dot = chipService.querySelector('.dot');
    if (dot) dot.className = `dot ${cfg.demo ? 'dot-cyan' : healthBad ? 'dot-err' : serviceOk ? 'dot-live' : S.healthErr ? 'dot-err' : 'dot-idle'}`;
  }
  setText(chipServiceText, serviceText);

  if (chipStream) {
    chipStream.className = `chip ${ws.cls}`;
    const dot = chipStream.querySelector('.dot');
    if (dot) dot.className = `dot ${ws.dot}`;
  }
  setText(chipStreamText, ws.text);

  const fb = faceBackend();
  if (chipModel) {
    const faceAvailable = cfg.demo ? true : (S.modelInfo?.face?.available ?? (fb && fb !== 'off'));
    chipModel.className = `chip ${fb === 'off' ? 'chip-err' : fb ? 'chip-ok' : 'chip-quiet'}`;
    chipModel.title = fb === 'off'
      ? '人脸模型未接入，当前只能看链路指标'
      : `人脸后端：${fb || '未知'}${S.modelInfo?.face?.reason ? ` · ${S.modelInfo.face.reason}` : ''}`;
    setText(chipModelText, fb ? `人脸 ${fb}` : '模型 —');
    if (fb === 'off') {
      chipModel.className = 'chip chip-err';
    } else if (faceAvailable === false) {
      chipModel.className = 'chip chip-warn';
    }
  }

  if (chipDemo) chipDemo.hidden = !(demoActive() && !cfg.demo);

  // 侧栏
  const side = $('#sideStatus');
  const sideDot = $('#sideDot');
  const sideStateText = $('#sideStateText');
  const sideHost = $('#sideHost');
  const sideMeta = $('#sideMeta');
  const sideProto = $('#sideProto');
  if (side) {
    let state = 'idle';
    let text = '未连接';
    let meta = '等待握手';
    if (cfg.demo) { state = 'open'; text = '演示数据运行中'; meta = '本地模拟 · 不请求服务端'; }
    else if (S.ws.state === 'open') { state = 'open'; text = '只读流已连接'; meta = `seq ${S.frames.get(S.selectedSid)?.seq ?? '—'} · ${relTime(S.ws.lastAt)}`; }
    else if (S.ws.state === 'connecting') { state = 'idle'; text = '正在连接'; meta = redactUrl(wsUrl()); }
    else if (S.ws.authError) { state = 'error'; text = '鉴权失败 4401'; meta = 'token 无效，已停止重连'; }
    else if (S.ws.degraded) { state = 'degraded'; text = '轮询模式'; meta = '/ws/view 未接入，2s 轮询'; }
    else if (S.health?.ok) {
      // 2号 19:35（第六轮报告 7.4）：上游降级 / detector 不是 yunet 时，
      // 「服务在线」这句会把坏消息说成好消息，必须标红并说人话。
      // 字段由后端 /healthz 透传（现在还没有，缺字段时这段不生效）。
      const deg = Array.isArray(S.health.degraded) ? S.health.degraded : [];
      const det = S.health.front_detector || (S.health.front && S.health.front.detector) || null;
      if (deg.length) {
        state = 'error';
        text = '服务在线 · 上游降级';
        meta = `${deg.join(' / ')} —— 人脸链路不完整，结论可能不可信`;
      } else if (det && String(det).toLowerCase() !== 'yunet') {
        state = 'error';
        text = '服务在线 · 检测器异常';
        meta = `front.detector = ${det}（应为 yunet）—— 人脸检测没走预期实现`;
      } else {
        state = 'open';
        text = '服务在线';
        meta = `REST ${S.healthMs ?? '—'}ms · 轮询`;
      }
    }
    else if (S.healthErr) { state = 'error'; text = '服务不可达'; meta = S.healthErr; }
    side.dataset.state = state;
    setText(sideStateText, text);
    setText(sideMeta, meta);
  }
  if (sideDot) {
    const hDeg = S.health && Array.isArray(S.health.degraded) ? S.health.degraded.length : 0;
    const hDet = S.health ? (S.health.front_detector || (S.health.front && S.health.front.detector) || '') : '';
    const hBad = hDeg > 0 || (hDet && String(hDet).toLowerCase() !== 'yunet');
    sideDot.className = `dot ${hBad ? 'dot-err' : cfg.demo || S.ws.state === 'open' || (S.health?.ok && !S.ws.degraded) ? 'dot-live' : S.ws.degraded ? 'dot-warn' : S.healthErr ? 'dot-err' : 'dot-idle'}`;
  }
  if (sideHost) sideHost.textContent = hostLabel(effectiveBase());
  if (sideProto) sideProto.textContent = S.health?.version || S.ws.protocol || '0.2';

  // 数据 pill
  const pill = $('#liveDataPill');
  const pillText = $('#liveDataText');
  const clearSid = $('#btnClearSid');
  if (clearSid) {
    clearSid.hidden = !cfg.sid;
    if (cfg.sid) clearSid.title = `只读订阅已过滤到 sid=${cfg.sid}`;
  }
  if (pill) {
    let st = 'off';
    let text = '等待数据';
    if (cfg.demo) { st = 'demo'; text = '演示数据 · 4fps'; }
    else if (S.ws.state === 'open') { st = 'live'; text = '实时流 · /ws/view'; }
    else if (S.ws.degraded || S.ws.attempts) { st = 'poll'; text = `轮询大盘 · ${((Number(cfg.pollMs) || 2000) / 1000).toFixed(0)}s`; }
    else if (S.health?.ok) { st = 'poll'; text = '仅 REST 大盘'; }
    pill.dataset.state = st;
    setText(pillText, text);
  }

  if (side && sideStateText && S.ws.state === 'open' && !cfg.demo) {
    const f = S.frames.get(S.selectedSid);
    if (f) setText(sideMeta, `seq ${f.seq ?? '—'} · ${relTime(f.t)}`);
  }

  updateNavBadge();
  updateWatermark();
}

function updateNavBadge() {
  const badgeEl = $('#navLiveBadge');
  if (!badgeEl) return;
  const n = liveSessions().length;
  badgeEl.textContent = String(n);
  badgeEl.dataset.zero = n === 0 ? 'true' : 'false';
  setText($('#liveCount'), `${n} 在场`);
  setText($('#recentCount'), `${(S.sessions.recent || []).length}`);
}

/* ---------- 横幅 ---------- */
function bannerDefs() {
  const list = [];
  if (cfg.demo) {
    list.push({
      key: 'demo-local',
      kind: 'demo',
      icon: 'i-play',
      html: '<b>演示数据</b> · 本页正在使用本地模拟帧，不是服务端结论。实时流与轮询均已暂停。',
      actions: [{ label: '退出演示', action: 'demo-off' }, { label: '打开设置', action: 'settings' }],
    });
  } else if (S.modelInfo?.demo_scores) {
    list.push({
      key: 'demo-server',
      kind: 'demo',
      icon: 'i-alert',
      html: '<b>服务端 demo_scores=true</b> · 服务端会自己编分数（<code>face.note="[DEMO] 假分数"</code>、<code>conf=0.5</code>），仅用于联调，不可当成真实结论。',
      actions: [],
    });
  }
  if (S.ws.authError) {
    list.push({
      key: 'ws-4401',
      kind: 'danger',
      icon: 'i-lock',
      html: '<b>只读通道鉴权失败（4401）</b> · token 无效，已停止自动重连。页面仍可用 REST 轮询看大盘。',
      actions: [{ label: '修改 token', action: 'settings' }],
    });
  }
  // 2号 19:35（报告 7.4）：上游自报降级 / detector 不是 yunet，要在页面上说出来。
  // 壳里没有 chipService，只有这条横幅是可见位置。
  const hDeg = S.health && Array.isArray(S.health.degraded) ? S.health.degraded : [];
  const hDet = S.health ? (S.health.front_detector || (S.health.front && S.health.front.detector) || '') : '';
  if (S.health?.ok && !cfg.demo && (hDeg.length || (hDet && String(hDet).toLowerCase() !== 'yunet'))) {
    list.push({
      key: 'upstream-degraded',
      kind: 'danger',
      icon: 'i-alert',
      html: hDeg.length
        ? `<b>上游自报降级</b> · ${hDeg.join(' / ')} —— 人脸链路不完整，本页结论可能不可信，先看采集窗口是否选对。`
        : `<b>人脸检测器不是 yunet</b> · 当前 front.detector=${hDet} —— 走了非预期实现，结果可能与验收口径不一致。`,
    });
  }
  if (S.healthErr && !S.health && !cfg.demo) {
    // 冷启动：窗口比服务端早起来几秒（启动器先把窗口拉起来给反馈），
    // 这段时间不该报"跨源被拦"让人以为坏了 —— 标成"正在启动"，连上自动消失。
    const booting = !S.healthAt && (S.healthFails || 0) <= 20;
    if (booting) {
      list.push({
        key: 'booting',
        kind: 'info',
        icon: 'i-clock',
        html: '<b>服务正在启动</b> · 首次启动约 10 秒（要加载人脸与生成轴模型），连上后这条会自动消失。',
      });
    } else {
      const cors = S.net.cors || S.healthErr.includes('CORS');
      list.push({
        key: 'rest-offline',
        kind: 'danger',
        icon: 'i-wifi-off',
        html: cors
          ? '<b>无法读取 API</b> · 浏览器可能拦住了跨源请求。推荐用本目录的 <code>python serve.py</code> 同源打开页面，或让服务端加 CORS。'
          : `<b>无法连接本机服务</b> · ${esc(S.healthErr)}。请确认服务端已监听 <code>127.0.0.1:8000</code>。`,
        actions: [{ label: '连接设置', action: 'settings' }, { label: '接口自检', action: 'system' }],
      });
    }
  }
  if (!cfg.demo && faceBackend() === 'off') {
    list.push({
      key: 'face-off',
      kind: 'warn',
      icon: 'i-face',
      html: '<b>人脸模型未接入（<code>face_backend=off</code>）</b> · 当前只能看链路指标，页面不展示判定结论。',
      actions: [{ label: '查看模型信息', action: 'system' }],
    });
  }
  if (!cfg.demo && S.ws.authError === false && (S.ws.degraded || (!cfg.ws))) {
    list.push({
      key: 'ws-degraded',
      kind: 'warn',
      icon: 'i-info',
      html: cfg.ws
        ? '<b>实时结果流 <code>/ws/view</code> 未接入</b> · 已退化为 <code>/api/sessions</code> 轮询（2s）。实时大卡与曲线需要该通道，轮询不会伪造实时分数。'
        : '<b>实时流已手动关闭</b> · 当前只用 <code>/api/sessions</code> 轮询大盘。',
      actions: cfg.ws ? [{ label: '重试连接', action: 'retry-ws' }, { label: '查看接口', action: 'system' }] : [{ label: '打开实时流', action: 'settings' }],
    });
  }
  if (S.sessionsErr && S.health?.ok && !cfg.demo) {
    list.push({
      key: 'sessions-err',
      kind: 'warn',
      icon: 'i-alert',
      html: `<b>会话列表拉取失败</b> · ${esc(S.sessionsErr)}`,
      actions: [{ label: '重试', action: 'refresh' }],
    });
  }
  // 冷启动那 8~10 秒里窗口比服务端早出来，model-info 必然拿不到；
  // 这段时间不该弹提示（2026-12-10 主人反馈「一进来就一条蓝条，重试才消失」）。
  // 只有服务端已连通、且这条请求连续失败约 20 秒（每 2 秒一次、>10 次）才提示是真问题。
  if (!S.modelInfo && !cfg.demo && S.health?.ok && (S.modelRetry || 0) > 10) {
    list.push({
      key: 'model-missing',
      kind: 'info',
      icon: 'i-info',
      html: '<b><code>/api/model-info</code> 未加载</b> · 阈值线与融合参数暂时缺省，不影响读取实时结论。',
      actions: [{ label: '重试', action: 'refresh-model' }],
    });
  }
  return list;
}

function renderBanners() {
  const stack = $('#bannerStack');
  if (!stack) return;
  const defs = bannerDefs();
  const sig = JSON.stringify(defs.map((d) => [d.key, d.html]));
  if (sig === S.bannersSig) return;
  S.bannersSig = sig;
  stack.replaceChildren();
  for (const d of defs) {
    const node = el('div', 'banner');
    node.dataset.kind = d.kind;
    node.dataset.key = d.key;
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('class', 'ico');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#${d.icon}`);
    icon.append(use);
    const body = el('div', 'banner-body');
    body.innerHTML = d.html;
    node.append(icon, body);
    if (d.actions && d.actions.length) {
      const actions = el('div', 'banner-actions');
      for (const a of d.actions) {
        const btn = el('button', 'link-btn', a.label);
        btn.type = 'button';
        btn.dataset.action = a.action;
        actions.append(btn);
      }
      node.append(actions);
    }
    stack.append(node);
  }
}

function renderFrameError() {
  const box = $('#frameError');
  const text = $('#frameErrorText');
  if (!box) return;
  if (!S.frameError) { box.hidden = true; return; }
  box.hidden = false;
  setText(text, `服务端返回错误，该帧不可信：${S.frameError.text}`);
}


/* ==========================================================================
 * 02 · 实时视图：会话列表 / 主判定 / 曲线 / 质量 / 复核 / 语音 / 指标 / 弹窗
 * ========================================================================== */

function levelLabel(level) {
  switch (level) {
    case 'low': return '低风险';
    case 'grey': return '灰区';
    case 'high': return '高风险';
    case 'unknown': return '风险未知';
    default: return level ? String(level) : '等级未知';
  }
}

function levelTone(level) {
  switch (level) {
    case 'low': return 'safe';
    case 'grey': return 'warning';
    case 'high': return 'danger';
    default: return 'neutral';
  }
}

function stateLabel(state) {
  switch (state) {
    case 'insufficient': return '证据不足';
    case 'ok': return '正常';
    case 'watching': return '疑似累计';
    case 'gated': return '已告警';
    default: return state ? String(state) : '未知';
  }
}

function toneForFused(fused) {
  if (!fused) return 'idle';
  switch (fused.state) {
    case 'insufficient': return 'idle';
    // high 级必须红：以前 level=high 但 state 还没到 gated 时会走 safe（绿），
    // 大标题「高风险迹象」被染成绿色，和右侧红色分区自相矛盾（2026-12-04 用户实测）。
    case 'ok': return fused.level === 'high' ? 'alert' : fused.level === 'grey' ? 'grey' : 'safe';
    case 'watching': return 'watch';
    case 'gated': return 'alert';
    default: return 'idle';
  }
}

function fusionParams() {
  const f = S.modelInfo?.fusion || {};
  return {
    ema_alpha: isNum(f.ema_alpha) ? Number(f.ema_alpha) : null,
    enter_p: isNum(f.enter_p) ? Number(f.enter_p) : null,
    exit_p: isNum(f.exit_p) ? Number(f.exit_p) : null,
    enter_hits: isNum(f.enter_hits) ? Number(f.enter_hits) : null,
    cooldown_s: isNum(f.cooldown_s) ? Number(f.cooldown_s) : null,
  };
}

/* ---------- 会话列表 ---------- */
function recheckRounds(summary) {
  const r = summary?.recheck;
  if (!r || typeof r !== 'object') return null;
  return isNum(r.rounds) ? Number(r.rounds) : isNum(r.runs) ? Number(r.runs) : null;
}

function renderSessions() {
  const liveBox = $('#liveSessionList');
  const recentBox = $('#recentSessionList');
  if (!liveBox || !recentBox) return;

  const live = liveSessions();
  if (!live.length) {
    liveBox.innerHTML = `<div class="sess-empty">${cfg.demo ? '演示会话启动中…' : '未发现活跃会话<br><span style="opacity:.7">等待采集端连入 /ws/session</span>'}</div>`;
  } else {
    liveBox.innerHTML = live.map((s) => {
      const frame = S.frames.get(s.sid);
      const fused = frame?.fused;
      const tone = toneForFused(fused);
      const ema = fused && isNum(fused.ema) ? fmt(fused.ema, 2) : DASH;
      const dur = isNum(s.duration_s) ? fmtDuration(s.duration_s) : '—';
      const fps = isNum(s.face_fps) ? `${Number(s.face_fps).toFixed(1)}fps` : '—';
      const active = S.selectedSid === s.sid ? ' is-active' : '';
      const title = fused ? `state=${fused.state} · level=${fused.level || '?'}` : '尚未收到帧';
      return `<button type="button" class="sess${active}" data-sid="${esc(s.sid)}" title="${esc(title)}">
        <span class="dot ${tone === 'alert' ? 'dot-err' : tone === 'watch' ? 'dot-warn' : tone === 'idle' ? 'dot-idle' : 'dot-live'}"></span>
        <span class="sess-main"><strong>${esc(sidShort(s.sid, 18))}</strong><small>${esc(dur)} · ${esc(fps)}</small></span>
        <span class="sess-side"><b>${esc(ema)}</b><small>EMA</small></span>
      </button>`;
    }).join('');
  }

  const recent = S.sessions.recent || [];
  if (!recent.length) {
    recentBox.innerHTML = `<div class="sess-empty" style="opacity:.75">暂无已结束会话</div>`;
  } else {
    recentBox.innerHTML = recent.slice(0, 10).map((s) => {
      const active = S.selectedSid === s.sid ? ' is-active' : '';
      const dur = isNum(s.duration_s) ? fmtDuration(s.duration_s) : '—';
      const rounds = recheckRounds(s);
      return `<button type="button" class="sess${active}" data-sid="${esc(s.sid)}" title="会话已结束 · ${esc(sidShort(s.sid, 24))}">
        <span class="dot dot-idle"></span>
        <span class="sess-main"><strong>${esc(sidShort(s.sid, 18))}</strong><small>已结束 · ${esc(dur)}</small></span>
        <span class="sess-side"><b>${rounds === null ? '—' : rounds}</b><small>复核</small></span>
      </button>`;
    }).join('');
  }
  updateNavBadge();
}

/* ---------- 主判定 ---------- */
/* 「证据不足」到底是因为什么。
 *
 * 以前这里直接吐服务端的 fused.note（"两路均未接入 · 无有效判定"），但实测有一条
 * live 会话 face_frames=493、face_fps=8.57、帧一直在来，只是 patch_px_median=89
 * （人脸补丁太小）导致整段降级 —— 那时候说"未接入"是错的，现场没人答得上
 * "到底连上没有"。所以优先用 /api/sessions 的会话级统计自己判一次，
 * 判不出来才退回 fused.note。
 *
 * 判据顺序与后端 reason 枚举对齐（no_frames / face_too_small / no_face /
 * degraded / recheck_unavailable），后端补上 reason 字段后直接把这里换掉即可。
 */
function insufficientReason(frame, summary) {
  const m = summary || {};
  // 2号 21:45 决策 1：本场已有结论（level=high/low）时，任何「证据不足」的理由都不许再说。
  // 起因：1号 20:35 抓到的顺序 bug 会让 reason=degraded 与 level=high 同时出现，
  // 页面照着 reason 走就会把「已锁定高危」写成「画面糊了」。
  const lvl0 = typeof m.level === 'string' ? m.level : '';
  const rs0 = typeof m.reason === 'string' ? m.reason : '';
  if (lvl0 === 'high') return '';
  // 2026-12-13：只有 reason=ok 的 low 才算"已下结论判了真人"；no_result / no_face /
  // degraded 这些理由下 level=low 只是"少数帧分低"，不能说"未发现异常"。
  if (lvl0 === 'low' && (!rs0 || rs0 === 'ok')) return '';
  const n = (v) => (typeof v === 'number' && isFinite(v) ? v : null);
  const ff = n(m.face_frames);
  const sf = n(m.small_face_frames);
  const fd = n(m.faces_done);
  const nr = n(m.faces_no_result);
  const deg = n(m.degraded_ratio);
  const patch = n(m.patch_px_median);
  const rk = m.recheck || {};
  const rkRuns = n(rk.runs);
  const rkOk = n(rk.ok);

  if (m.reason) {
    // 后端已经给出结构化原因：只做翻译，不再自己猜。
    // 枚举以 1号 17:16 那封为准：no_frames / face_too_small / no_result /
    // too_few_frames / recheck_failed / ok，另有 patch_no_face（框选/采集错位）。
    // 2号 17:31 定：2102 不新增枚举，靠 fused.counters.no_face_upstream 分文案。
    const cnt = m.counters && typeof m.counters === 'object' ? m.counters : {};
    const nfu = n(cnt.no_face_upstream);
    const cntNr = n(cnt.no_result);
    const noResultBase = cntNr !== null ? cntNr : nr;
    const noResultText = noResultBase !== null && nfu !== null && nfu > noResultBase * 0.5
      ? `复核没拿到结论：画面里没找到人脸，把脸摆正或重开采集。`
      : `复核没拿到结论（上游拒收 / 超时），等下一轮。`;
    const map = {
      no_frames: '还没收到画面帧 —— 采集没连上。',
      face_too_small: '人脸太小，判不动 —— 把窗口放大或让人靠近镜头。',
      no_result: noResultText,
      too_few_frames: '有效帧还不够 3 帧，正在累计。',
      recheck_failed: '复核服务连不上，本帧只走本地判据。',      // 2号 18:2x 踩过的坑：抓了会议「详情页」（空白 + 一个 40px 头像），
      // reason 是 patch_no_face、face_fps 正常，光看 reason 会误判成「框选错位」。
      // 上游同时报 2102 就说明画面里压根没人脸，先让人入镜 / 换窗口。
      patch_no_face: nfu !== null && nfu > 0
        ? `补丁里检不到脸 —— 确认窗口里有人脸（别选详情页 / 空白页）。`
        : '补丁里检不到脸 —— 多半是框选错位，重新框一次。',
      // 旧口径/兜底，保留以免历史会话读着是空白
      // 1号 17:5x 明确：后端不发 no_face，上游 2102 走 no_result；
      // 真正的「补丁里没脸」是 patch_no_face。所以这里只做别名。
      no_face: '框里没找到人脸，把脸摆正或重新选窗口',
      no_usable_score: '这一帧两路都没给出分数，暂不下结论。',
      // 2号 19:35（第七轮分工）：这三条是 1号 要拆出来的新枚举，先把话术备好。
      degraded: '画面被磨平了（重度磨皮/降噪），证据不足，换个清晰画面或关掉美颜',
      upstream_timeout: '复核超时，等下一轮（不用重开采集）',
      recheck_unavailable: '复核服务暂不可用，本帧只走本地判据。',
    };
    // 2号 19:15 实测：演示视频 heavy_ratio 0.958，reason 仍是 patch_no_face，
    // 页面只会落到「证据不足」而说不出是哪一类。磨皮 > 一半时先按磨皮说。
    // 1号 19:30 定：degraded = heavy_ratio>=0.8 且 recheck.ok>=3 且 level 还是空/grey。
    // 这里只做旧数据的兜底（新枚举没到、reason 还是 patch_no_face 那批），判据跟齐他，
    // 不然「糊但已判真人」会被说成看不清，方向反了。
    const heavyNow = n(m.heavy_ratio) !== null ? n(m.heavy_ratio) : heavyFromGrades(m.grades, null);
    const lvl = typeof m.level === 'string' ? m.level : '';
    const noVerdictYet = lvl === '' || lvl === 'grey' || (rs0 && rs0 !== 'ok');
    if (heavyNow !== null && heavyNow >= 0.8 && noVerdictYet && m.reason !== 'no_frames') {
      return `画面被磨平了（重度磨皮/降噪，2 档占 ${Math.round(heavyNow * 100)}%），证据不足，换个清晰画面或关掉美颜`;
    }
    if (map[m.reason]) {
      // 2号 20:08 P1-12：frame_misalign=true 时优先说「框对不上」。
      // 这时 reason 仍是 patch_no_face / no_result，照 reason 说会把我们自己的
      // 坐标错位讲成「窗口里没人」，方向刚好反了。
      if (m.frame_misalign === true) {
        return '框取和画面坐标系对不上（frame_misalign）—— 重开采集或重新框选，不是窗口里没人。';
      }
      return map[m.reason];
    }
  }

  if (ff !== null && ff === 0) return '还没收到画面帧 —— 采集没连上。';
  if (sf !== null && ff) {
    const ratio = sf / ff;
    if (ratio > 0.5) {
      return '人脸太小，判不动 —— 把窗口放大或让人靠近镜头。';
    }
  }
  if (nr !== null && fd && nr / fd > 0.5) return '复核大多没拿到结论，当前不给判定。';
  if (deg !== null && deg > 0.8) return `本段多数帧被降级（画质 / 尺寸不足），结论仅供参考。`;
  if (rkRuns && rkOk !== null && rkOk / rkRuns < 0.5) {
    return `复核服务异常，本帧只走本地判据。`;
  }

  const note = frame?.fused?.note;
  // 服务端的兜底文案「两路均未接入 · 无有效判定」在"已接入但降级"时是错的：
  // 那时会话统计还没取到（列表接口超时/刚重启），不能把它当成"没连上"。
  const genericNote = !!note && /未接入|无有效判定/.test(note);
  if (note && !genericNote) return /[。！？]$/.test(note) ? note : `${note}。`;
  const reasons = [];
  const face = frame?.face;
  const audio = frame?.audio;
  if (!face || face.p_fake === null || face.p_fake === undefined) reasons.push('未检出可用人脸 / 人脸过小');
  if (!audio || audio.p_fake === null || audio.p_fake === undefined) reasons.push('语音通道暂无有效结论');
  if (reasons.length) return `${reasons.join('；')}。`;
  if (genericNote) {
    return '只读通道已连上，但会话统计还没取到（列表接口超时或服务刚重启），几秒后会自动重试。';
  }
  return '等待足够证据。';
}

function qualityName(q) {
  if (!q) return '未评估';
  if (q.name) return q.name;
  switch (q.grade) {
    case 0: return '清晰';
    case 1: return '轻微平滑';
    case 2: return '明显磨皮/降噪';
    case -1: return '未评估';
    default: return '未知档位';
  }
}

/* 判定卡到底该听哪一路。
 *
 * `/ws/view` 是一条流混两个会话：画面会话（face_frames>0）和桌宠的纯语音会话
 * （face_frames=0，只有 audio_frames），两者的 fused 交替到达。之前按
 * S.selectedSid 取帧，一旦选中的是纯语音那路，判定卡就会在两套结论之间来回跳，
 * 或者干脆停在「证据不足 / 两路均未接入」。
 *
 * 规则（用户手点过就不管，尊重手动选择）：
 *   1. 有人脸帧的会话优先；2. 有 fused 的优先；3. 其余按 face_frames 多少。
 * 纯语音那路的帧只用来更新音频电平和时序，不覆盖结论卡。
 */
function verdictSid() {
  if (S.userPicked && S.selectedSid) return S.selectedSid;
  const cands = new Set();
  liveSessions().forEach((s) => { if (s && s.sid) cands.add(s.sid); });
  S.frames.forEach((f, sid) => { if (f && f.fused) cands.add(sid); });
  let best = null;
  let bestScore = -1;
  cands.forEach((sid) => {
    const sum = findSummary(sid);
    const frameObj = S.frames.get(sid);
    // 1号 会在每帧里补 face_frames；有就用帧上的，没有退回会话统计
    const ff = Number(
      (frameObj && frameObj.face_frames != null ? frameObj.face_frames : null) ??
      (sum ? sum.face_frames : 0)
    ) || 0;
    const fused = frameObj?.fused || null;
    let score = 0;
    if (ff > 0) score += 4;
    if (fused) score += 2;
    if (sid === S.selectedSid) score += 1;
    if (score > bestScore) { bestScore = score; best = sid; }
  });
  return best || S.selectedSid || null;
}

function renderLive() {
  const card = $('#verdictCard');
  if (!card) return;
  let sid = verdictSid();
  // 兜底：选中的会话已经结束、但还有在线会话时，自动跟到在线的那一路，
  // 避免“重开检测后大卡一直停在上一场的会话已结束”。
  if (sid && !isLiveSid(sid) && liveSessions().length) {
    sid = bestLiveSid() || liveSessions()[0].sid;
    S.selectedSid = sid;
  }
  const frame = sid ? S.frames.get(sid) : null;
  // 帧的 sid 有时属于刚结束的那一场（WS 还在推旧帧），它的统计已从 live 里消失；
  // 这种情况下退回"当前选中的在线会话"的统计，别让判定卡去念服务端的兜底 note。
  const summary = (sid ? findSummary(sid) : null) ||
                  (S.selectedSid ? findSummary(S.selectedSid) : null);
  const ended = !!(sid && isRecentSid(sid) && !isLiveSid(sid));
  const fused = !ended && frame?.fused ? frame.fused : null;
  const faceOff = !cfg.demo && faceBackend() === 'off';

  let tone = 'idle';
  let title = '等待实时数据';
  let sub = '正在连接只读结果流 /ws/view…';
  let ema = null;
  let showGauge = false;
  let chips = [];
  let note = '';
  let subFromSession = false;   // 结论说明来自会话级统计（而不是服务端 fused.note）

  if (ended) {
    title = '会话已结束';
    sub = '历史会话只保留聚合统计，没有逐帧结论可以继续回放。';
  } else if (!frame) {
    if (faceOff) {
      title = '人脸模型未接入';
      sub = 'face_backend=off：当前只能看链路指标，页面不展示判定结论。';
    } else if (summary) {
      title = '等待这一路的结果帧';
      sub = '已发现会话，但 /api/sessions 不含逐帧分数；实时结论需 /ws/view。';
    } else if (S.ws.state === 'open') {
      title = '等待结果帧';
      sub = '只读通道已连接，尚未收到任何会话的 fused。';
    } else if (cfg.demo) {
      title = '演示引擎启动中';
      sub = '本地模拟帧即将到达。';
    } else if (S.ws.degraded) {
      title = '实时通道未接入';
      sub = '已退化为 /api/sessions 轮询；轮询不会伪造实时分数。';
    }
  } else if (!fused) {
    title = '本帧没有结论';
    sub = 'fused 字段缺席 = 这一帧没有这项证据，不是 0，也不是「真人」。';
  } else if (faceOff) {
    title = '人脸模型未接入';
    sub = 'face_backend=off：当前只能看链路指标，页面不展示判定结论。';
  } else {
    tone = toneForFused(fused);
    ema = isNum(fused.ema) ? Number(fused.ema) : null;
    showGauge = ema !== null;
    const hits = isNum(fused.hits) ? Number(fused.hits) : null;
    const need = isNum(fused.need_hits) ? Number(fused.need_hits) : null;
    switch (fused.state) {
      case 'insufficient':
        {
          // 决策 1 的落地：两路还没给结论，但这**场**已经判过了（level=high/low），
          // 就以会话结论为准，不把「证据不足」和理由一起摊在用户面前。
          const lvlS = summary && typeof summary.level === 'string' ? summary.level : '';
          const rsS = summary && typeof summary.reason === 'string' ? summary.reason : '';
          // 2026-12-13：同上——只有 reason=ok 的 low 才是"判了真人"，否则走"证据不足"。
          if (lvlS === 'high' || (lvlS === 'low' && (!rsS || rsS === 'ok'))) {
            title = lvlS === 'high' ? '高风险迹象' : '未发现异常迹象';
            sub = '';
            subFromSession = false;
            break;
          }
        }
        title = '证据不足';
        {
          const why = insufficientReason(frame, summary);
          const rawNote = fused.note ? (/[。！？]$/.test(fused.note) ? fused.note : `${fused.note}。`) : '';
          sub = why;
          // 能走到这里说明 /ws/view 已经送来了这一帧 —— 那就是"接了但没结论"，
          // 不能说"未接入"。服务端那句措辞在现场会被追问，这里兜一层。
          if (sub === rawNote && /未接入/.test(rawNote)) {
            sub = '已接入画面，但这一帧两路都没给出可用分数（人脸过小 / 语音暂无结论），暂不下结论。';
          }
          // 自己按会话统计判出来了就别再把服务端那句「两路均未接入」贴到卡片底部
          subFromSession = sub !== rawNote;
        }
        break;
      case 'ok':
        if (Array.isArray(fused.basis) && fused.basis.includes('static')) {
          // 高危来自"画面静止"这条物理轴，不是模型说像 AI
          title = '非实时画面（疑似静态图/回放）';
          sub = '';
        } else if (fused.evidence === 'weak') {
          // 服务端已明确标注"证据衰减"：这时说"未发现异常"等于把沉默当清白
          title = '证据不足';
          sub = '画面被明显磨皮/降噪，本帧证据已衰减，服务端不据此下结论。';
        } else if (fused.level === 'low') {
          title = '未发现异常迹象';
          sub = '';
        } else if (fused.level === 'grey') {
          title = '灰区，不下结论';
          sub = '';
        } else if (fused.level === 'high') {
          title = '高风险迹象';
          sub = '';
        } else {
          title = '未发现异常迹象';
          sub = '';
        }
        break;
      case 'watching':
        title = '疑似，正在累计';
        sub = '';
        break;
      case 'gated':
        if (Array.isArray(fused.basis) && fused.basis.includes('static')) {
          title = '画面非实时（疑似静态图/回放）';
          sub = '静态图、回放、冻结帧不能作为实时证据。';
        } else {
          title = '疑似 AI 合成';
          sub = '';
        }
        break;
      default:
        title = '状态未知';
        sub = `服务端返回 fused.state = ${fused.state ?? DASH}，页面不做推断。`;
    }

    if (fused.level) {
      chips.push({ text: `level · ${levelLabel(fused.level)}`, tone: levelTone(fused.level), title: 'fused.level' });
    }
    if (fused.single_modal) {
      chips.push({ text: '单模态', tone: 'warning', title: '只有一路模态在投票，服务端已把总分按 0.9 折' });
    }
    if (frame.face?.quality?.grade >= 1) {
      chips.push({
        text: frame.face.quality.grade >= 2 ? '画面明显磨皮/降噪' : '画面轻微平滑',
        tone: frame.face.quality.grade >= 2 ? 'warning' : 'neutral',
        title: qualityName(frame.face.quality),
      });
    }
    if (fused.evidence === 'weak') chips.push({ text: '证据衰减', tone: 'warning', title: '本帧证据被衰减，告警门槛已 +1' });
    if (fused.recheck_escalated) chips.push({ text: '复核升级', tone: 'orange', title: '重模型复核把结论升级为高风险' });
    /* ---- 最新后端（2026-12-04）新增的三条证据轴 ---- */
    if (isNum(fused.face_smooth)) {
      chips.push({
        text: `人脸平滑分 ${Number(fused.face_smooth).toFixed(2)}${isNum(fused.face_hist_n) ? ` · ${fused.face_hist_n} 批` : ''}`,
        tone: 'neutral',
        title: 'fused.face_smooth = 批内 p75 → 跨批中位数，这才是进融合的人脸分；单批复核分只是原始值',
      });
    }
    if (fused.generated_alert) {
      const ga = fused.generated_alert;
      chips.push({
        text: `整脸生成命中 ${isNum(ga.score) ? Number(ga.score).toFixed(2) : ''}`,
        tone: 'danger',
        title: `generated_alert：判定头命中（补丁 ${ga.patch_px ?? '?'}px，${ga.hold_s ?? '?'}s 内有效）；方案 A 只抬到「可疑」`,
      });
    }
    if (fused.static_suspect) {
      chips.push({ text: 'L2 静止/翻拍证据', tone: 'orange', title: String(fused.static_suspect) });
    }
    // 2号 17:31 → 20:08 P1-12：2102 不进枚举，用 counters 说人话。
    // 五个计数全给（0 也显示，灰），单看某个键会漏掉"这一场到底有没有帧"。
    counterItems(fused.counters, fused.frame_misalign).forEach((it) => {
      chips.push({ text: it.text, tone: it.tone, title: it.title });
    });
    const noteParts = [];
    if (fused.note && !subFromSession) noteParts.push(fused.note);
    if (fused.generated_alert) {
      noteParts.push(`整脸生成判定头命中（score ${isNum(fused.generated_alert.score) ? Number(fused.generated_alert.score).toFixed(2) : '?'}，补丁 ${fused.generated_alert.patch_px ?? '?'}px），${fused.generated_alert.hold_s ?? 30}s 内有效`);
    }
    if (fused.static_suspect) noteParts.push(`L2：${fused.static_suspect}`);
    if (fused.audio_weak && fused.audio_weak_note) noteParts.push(fused.audio_weak_note);
    if (frame.face?.note) noteParts.push(frame.face.note);
    if (!noteParts.length && fused.evidence === 'weak') noteParts.push('画面被明显磨皮/降噪，本帧证据已衰减。');
    note = noteParts.join(' · ');
  }

  card.dataset.tone = tone;
  setText($('#verdictSid'), sid || '未选择会话');
  setText($('#verdictTime'), frame && !ended ? `${fmtHm(frame.t)} · seq ${frame.seq ?? DASH}` : '');
  setText($('#verdictTitle'), title);
  setText($('#verdictSub'), sub);

  const emaEl = $('#emaValue');
  setText(emaEl, ema === null ? DASH : fmt(ema, 2));
  setDash(emaEl, ema === null);
  setText($('#emaHint'), ema === null
    ? '服务端未给出 ema'
    : fused?.state === 'gated'
      ? '模型置信 · fused.ema'
      : '融合分 · fused.ema');

  const marker = $('#gaugeMarker');
  if (marker) {
    marker.classList.toggle('is-on', showGauge);
    marker.style.left = `${showGauge ? clamp(ema * 100, 0, 100) : 0}%`;
  }

  const basisRow = $('#basisRow');
  if (basisRow) {
    basisRow.replaceChildren();
    const basis = fused?.basis;
    if (Array.isArray(basis) && basis.length) {
      for (const b of basis) {
        const map = { face: ['人脸证据', 'badge-info'], audio: ['语音证据', 'badge-neutral'], recheck: ['重模型复核', 'badge-violet'], static: ['静止证据', 'badge-warning'] };
        const [label, cls] = map[b] || [String(b), 'badge-neutral'];
        basisRow.append(badge(label, cls, `basis: ${b}`));
      }
    } else {
      basisRow.append(el('span', 'empty-inline', DASH));
    }
  }

  const hitsNum = $('#hitsNum');
  const hitsBar = $('#hitsBarFill');
  if (hitsNum) {
    const hits = fused && isNum(fused.hits) ? Number(fused.hits) : null;
    const need = fused && isNum(fused.need_hits) ? Number(fused.need_hits) : null;
    if (hits === null || need === null) {
      setText(hitsNum, DASH);
      if (hitsBar) hitsBar.style.width = '0%';
    } else {
      setText(hitsNum, `${hits} / ${need}`);
      if (hitsBar) hitsBar.style.width = `${clamp((hits / Math.max(1, need)) * 100, 0, 100)}%`;
    }
  }

  renderChips($('#verdictChips'), chips);

  const noteEl = $('#verdictNote');
  if (noteEl) {
    noteEl.hidden = !note;
    if (note) setText(noteEl, note);
  }

  renderQuality(frame);
  renderRecheck(frame);
  renderAudio(frame);
  renderMetrics();
  updateGaugeThresholds();
  updateGaugeZoneActive(showGauge ? zoneOfPct(ema, fusionParams()) : null);
  lxUpdateStandbyMeta();
}

function updateGaugeThresholds() {
  const p = fusionParams();
  const gauge = $('#gauge');
  const track = $('.gauge-track');
  const tickExit = $('#tickExit');
  const tickEnter = $('#tickEnter');
  if (!track) return;
  const exitPct = p.exit_p === null ? null : clamp(p.exit_p * 100, 0, 100);
  const enterPct = p.enter_p === null ? null : clamp(p.enter_p * 100, 0, 100);
  const host = gauge || track;
  if (exitPct !== null) host.style.setProperty('--exit', `${exitPct}%`);
  if (enterPct !== null) host.style.setProperty('--enter', `${enterPct}%`);
  if (tickExit) {
    tickExit.hidden = exitPct === null;
    if (exitPct !== null) tickExit.style.left = `${exitPct}%`;
  }
  if (tickEnter) {
    tickEnter.hidden = enterPct === null;
    if (enterPct !== null) tickEnter.style.left = `${enterPct}%`;
  }
  updateGaugeZones(p.exit_p, p.enter_p);
}

/* 三色分区标注：名称固定，区间随阈值走，避免标注与色带对不上 */
function updateGaugeZones(exitP, enterP) {
  const low = $('#gzLowRange');
  const grey = $('#gzGreyRange');
  const high = $('#gzHighRange');
  const fmt = (v) => v.toFixed(2);
  if (low) low.textContent = exitP === null ? '—' : `0.00–${fmt(exitP)}`;
  if (grey) grey.textContent = (exitP === null || enterP === null) ? '—' : `${fmt(exitP)}–${fmt(enterP)}`;
  if (high) high.textContent = enterP === null ? '—' : `${fmt(enterP)}–1.00`;
}

/* 按当前 ema 指出落在哪一段；阈值缺失时不做判断 */
function zoneOfPct(v, p) {
  if (v === null || !p || (p.exit_p === null && p.enter_p === null)) return null;
  if (p.enter_p !== null && v >= p.enter_p) return 'high';
  if (p.exit_p !== null && v >= p.exit_p) return 'grey';
  return 'low';
}

function updateGaugeZoneActive(zone) {
  const wrap = document.querySelector('.gauge-zlegend');
  if (!wrap) return;
  wrap.classList.toggle('has-active', zone !== null);
  wrap.querySelectorAll('.gz').forEach((el) => {
    const key = el.classList.contains('gz-high') ? 'high'
      : el.classList.contains('gz-grey') ? 'grey' : 'low';
    const on = zone !== null && zone === key;
    el.classList.toggle('is-active', on);
    if (on) el.setAttribute('aria-current', 'true');
    else el.removeAttribute('aria-current');
  });
}

/* ---------- 曲线 ---------- */
function seriesFor(sid) {
  return (sid && S.series.get(sid)) || [];
}

function chartSeries() {
  const sid = S.selectedSid;
  if (!sid) return [];
  if (isRecentSid(sid) && !isLiveSid(sid)) return [];
  return seriesFor(sid);
}

function chartFps(arr) {
  if (!arr || arr.length < 2) return null;
  const tail = arr.slice(-16);
  const span = tail[tail.length - 1].t - tail[0].t;
  if (span <= 0) return null;
  return ((tail.length - 1) * 1000) / span;
}

function renderChart() {
  const arr = chartSeries();
  const ended = !!(S.selectedSid && isRecentSid(S.selectedSid) && !isLiveSid(S.selectedSid));
  const empty = $('#chartEmpty');
  if (empty) {
    empty.hidden = arr.length > 0;
    const p = empty.querySelector('p');
    if (p) p.textContent = ended ? '会话已结束，没有可回放的曲线' : '等待 /ws/view 帧数据';
    const small = empty.querySelector('small');
    if (small) small.innerHTML = ended
      ? '历史页只提供聚合统计；曲线需在会话进行时由页面自行缓冲。'
      : '只保留最近 60 秒 / 240 点；<code>seq</code> 跳号不会清空曲线';
  }
  setText($('#statSamples'), String(arr.length));
  const fps = chartFps(arr) ?? (isNum(findSummary(S.selectedSid)?.face_fps) ? Number(findSummary(S.selectedSid).face_fps) : null);
  setText($('#statFps'), fps === null ? DASH : `${fps.toFixed(1)} fps`);
  if (arr.length) {
    const vals = arr.map((p) => p.ema);
    const avg = vals.reduce((a, b) => a + b, 0) / vals.length;
    const peak = Math.max(...vals);
    setText($('#statAvg'), fmt(avg));
    setText($('#statPeak'), fmt(peak));
  } else {
    setText($('#statAvg'), DASH);
    setText($('#statPeak'), DASH);
  }
  drawChart();
}

function drawChart() {
  const canvas = $('#trendCanvas');
  const wrap = $('#chartWrap');
  if (!canvas || !wrap) return;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const arr = chartSeries();
  const p = fusionParams();
  const pad = { l: 31, r: 12, t: 14, b: 20 };
  const plotW = width - pad.l - pad.r;
  const plotH = height - pad.t - pad.b;
  const y = (v) => pad.t + (1 - clamp(v, 0, 1)) * plotH;

  // 网格
  ctx.font = '9px "Bahnschrift","Segoe UI",sans-serif';
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'right';
  for (let i = 0; i <= 4; i += 1) {
    const v = i / 4;
    const yy = y(v);
    ctx.beginPath();
    ctx.moveTo(pad.l, yy);
    ctx.lineTo(width - pad.r, yy);
    ctx.strokeStyle = i === 0 ? 'rgba(16,24,40,.14)' : 'rgba(16,24,40,.07)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = 'rgba(90,102,120,.85)';
    ctx.fillText(v.toFixed(2), pad.l - 7, yy);
  }

  if (!arr.length) {
    S.chart.geom = null;
    return;
  }

  const end = arr[arr.length - 1].t;
  const start = end - 60000;
  const x = (t) => pad.l + ((t - start) / 60000) * plotW;

  // 时间刻度
  ctx.textAlign = 'center';
  for (let i = 0; i <= 4; i += 1) {
    const t = start + (60000 * i) / 4;
    const xx = x(t);
    ctx.beginPath();
    ctx.moveTo(xx, pad.t);
    ctx.lineTo(xx, pad.t + plotH);
    ctx.strokeStyle = 'rgba(16,24,40,.05)';
    ctx.stroke();
    ctx.fillStyle = 'rgba(90,102,120,.85)';
    const label = i === 4 ? 'now' : `-${Math.round((end - t) / 1000)}s`;
    ctx.fillText(label, xx, height - 8);
  }

  // 阈值线
  const drawThreshold = (v, color, label) => {
    if (v === null) return;
    const yy = y(v);
    ctx.save();
    ctx.setLineDash([3, 4]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, yy);
    ctx.lineTo(width - pad.r, yy);
    ctx.stroke();
    ctx.restore();
    ctx.fillStyle = color;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'bottom';
    ctx.font = '8px "Bahnschrift","Segoe UI",sans-serif';
    ctx.fillText(label, width - pad.r - 2, yy - 2);
  };
  drawThreshold(p.enter_p, 'rgba(192,42,58,.40)', `enter ${p.enter_p?.toFixed(2) ?? ''}`);
  drawThreshold(p.exit_p, 'rgba(154,100,0,.40)', `exit ${p.exit_p?.toFixed(2) ?? ''}`);

  // EMA 面积
  const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + plotH);
  grad.addColorStop(0, 'rgba(10,132,255,.14)');
  grad.addColorStop(1, 'rgba(72,226,255,0)');
  ctx.beginPath();
  ctx.moveTo(x(arr[0].t), y(arr[0].ema));
  for (const pt of arr) ctx.lineTo(x(pt.t), y(pt.ema));
  ctx.lineTo(x(arr[arr.length - 1].t), pad.t + plotH);
  ctx.lineTo(x(arr[0].t), pad.t + plotH);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  // EMA 线
  ctx.save();
  ctx.beginPath();
  ctx.moveTo(x(arr[0].t), y(arr[0].ema));
  for (const pt of arr) ctx.lineTo(x(pt.t), y(pt.ema));
  ctx.strokeStyle = '#0A84FF';
  ctx.lineWidth = 1.8;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.shadowColor = 'rgba(10,132,255,.22)';
  ctx.shadowBlur = 7;
  ctx.stroke();
  ctx.restore();

  // 单帧 p_fake
  ctx.save();
  ctx.setLineDash([2.5, 3]);
  ctx.strokeStyle = 'rgba(90,75,181,.55)';
  ctx.lineWidth = 1;
  let open = false;
  for (const pt of arr) {
    if (pt.pf === null || pt.pf === undefined) { open = false; continue; }
    const xx = x(pt.t);
    const yy = y(pt.pf);
    if (!open) { ctx.beginPath(); ctx.moveTo(xx, yy); open = true; }
    else ctx.lineTo(xx, yy);
  }
  ctx.stroke();
  ctx.restore();

  // 最新点
  const last = arr[arr.length - 1];
  const lx = x(last.t);
  const ly = y(last.ema);
  ctx.beginPath();
  ctx.arc(lx, ly, 5.5, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(10,132,255,.16)';
  ctx.fill();
  ctx.beginPath();
  ctx.arc(lx, ly, 2.6, 0, Math.PI * 2);
  ctx.fillStyle = '#0A84FF';
  ctx.fill();

  S.chart.geom = { arr, x, y, pad, width, height, end, start, plotW, plotH };

  // hover
  if (S.chart.hoverX !== null) {
    const hoverT = start + ((S.chart.hoverX - pad.l) / plotW) * 60000;
    let nearest = arr[0];
    for (const pt of arr) {
      if (Math.abs(pt.t - hoverT) < Math.abs(nearest.t - hoverT)) nearest = pt;
    }
    const hx = x(nearest.t);
    ctx.save();
    ctx.setLineDash([2, 3]);
    ctx.strokeStyle = 'rgba(16,24,40,.20)';
    ctx.beginPath();
    ctx.moveTo(hx, pad.t);
    ctx.lineTo(hx, pad.t + plotH);
    ctx.stroke();
    ctx.restore();
    ctx.beginPath();
    ctx.arc(hx, y(nearest.ema), 3.4, 0, Math.PI * 2);
    ctx.fillStyle = '#0A84FF';
    ctx.fill();
    if (nearest.pf !== null && nearest.pf !== undefined) {
      ctx.beginPath();
      ctx.arc(hx, y(nearest.pf), 2.6, 0, Math.PI * 2);
      ctx.fillStyle = '#a996ff';
      ctx.fill();
    }
    const tip = $('#chartTip');
    if (tip) {
      tip.hidden = false;
      tip.innerHTML = `<div>${esc(fmtHm(nearest.t))}</div><div class="t-ema">EMA <b>${esc(fmt(nearest.ema))}</b></div><div class="t-raw">p_fake <b>${esc(nearest.pf === null || nearest.pf === undefined ? DASH : fmt(nearest.pf))}</b></div>`;
      const left = clamp(hx, 70, width - 70);
      tip.style.left = `${left}px`;
      tip.style.top = `${Math.max(34, y(Math.max(nearest.ema, nearest.pf ?? 0)) - 10)}px`;
    }
  }
}

function scheduleChart() {
  if (S.chart.raf) return;
  S.chart.raf = requestAnimationFrame(() => {
    S.chart.raf = 0;
    drawChart();
  });
}

/* ---------- 画面质量 ---------- */
function renderQuality(frame) {
  const q = frame?.face?.quality || null;
  const fused = frame?.fused || null;
  const grade = q && isNum(q.grade) ? Number(q.grade) : -1;
  const has = !!q;
  const name = has ? qualityName(q) : '未评估';
  const dial = $('#gradeDial');
  const num = $('#gradeNum');
  const pill = $('#qualityPill');
  const steps = $$('#gradeSteps i');
  const badgesBox = $('#qualityBadges');

  if (dial) dial.dataset.grade = String(grade);
  setText(num, has && grade >= 0 ? String(grade) : '—');
  setText($('#qualityName'), has ? name : '等待画面质量');
  if (pill) {
    pill.dataset.grade = String(grade);
    setText(pill, has ? name : '未评估');
  }
  for (const st of steps) {
    st.classList.toggle('is-active', has && Number(st.dataset.g) === grade);
  }
  setText($('#qFacePx'), q && isNum(q.face_px) ? `${q.face_px} px` : DASH);
  setText($('#qFactor'), q && isNum(q.factor) ? Number(q.factor).toFixed(2) : DASH);
  setText($('#qEdge'), q && isNum(q.edge_density) ? Number(q.edge_density).toFixed(3) : DASH);

  /* ---- 2026-12-04 接入最新后端的证据轴：整脸生成 / 拍屏 / 眨眼 ---- */
  const gen = frame?.face?.generated || null;
  const genEl = $('#qGenerated');
  if (genEl) {
    if (!gen) {
      setText(genEl, '未启用');
      genEl.title = '本帧没有 generated 字段：服务端整脸生成判定头未加载（缺特征模型或判定头权重时按设计降级为不判定）';
      genEl.style.color = '';
    } else {
      const st = String(gen.state || 'unknown');
      const label = { suspected: '命中', clear: '未命中', not_supported: '未启用', uncertain: '不确定' }[st] || st;
      if (st === 'not_supported') {
        setText(genEl, '未启用（缺判定头/特征权重）');
      } else {
        const score = isNum(gen.score) ? Number(gen.score).toFixed(2) : DASH;
        setText(genEl, `${label} ${score}${isNum(gen.thr) ? ` / 阈值 ${Number(gen.thr).toFixed(2)}` : ''}`);
      }
      genEl.title = `state=${st} · mode=${gen.mode || '?'} · patch=${gen.patch_px ?? '?'}px · lap_var=${gen.lap_var ?? '?'} · gated=${gen.gated}${gen.reason ? ` · ${gen.reason}` : ''}`;
      genEl.style.color = st === 'suspected' ? 'var(--red)' : '';
    }
  }
  const rec = frame?.face?.recapture || null;
  const recEl = $('#qRecapture');
  if (recEl) {
    if (!rec) {
      setText(recEl, DASH);
      recEl.title = '本帧没有 recapture 字段（服务端每 6 帧算一次）';
    } else {
      const st = String(rec.state || 'unknown');
      const label = { screen_like: '疑似拍屏', not_screen: '未见拍屏纹', disabled: '仅记录（未标定）', unknown: '未知' }[st] || st;
      setText(recEl, `hfr ${isNum(rec.hfr) ? Number(rec.hfr).toFixed(3) : DASH} · ${label}`);
      recEl.title = `recapture.state=${st} · 样本数 n=${rec.n ?? '?'}`;
    }
  }
  const live = frame?.face?.live || null;
  const liveEl = $('#qBlink');
  if (liveEl) {
    if (!live) {
      setText(liveEl, '未提供');
      liveEl.title = '本帧没有 blink 证据：浏览器采集端做不到可靠的眨眼检测，L2「30 秒未见眨眼」这条证据轴因此不生效';
    } else {
      const st = String(live.state || 'unknown');
      const label = { warming: '预热中', ok: '可见', none: '未检测到眨眼', unknown: '不可用' }[st] || st;
      setText(liveEl, `${label}${isNum(live.count) ? ` · ${live.count} 次` : ''}${isNum(live.cover) ? ` · 覆盖 ${(Number(live.cover) * 100).toFixed(0)}%` : ''}`);
      liveEl.title = `state=${st} · window_s=${live.window_s ?? '?'} · seconds=${live.seconds ?? '?'}`;
      liveEl.style.color = st === 'none' ? 'var(--amber)' : '';
    }
  }

  if (q?.note) setText($('#qualityNote'), q.note);
  else if (!has) setText($('#qualityNote'), '本帧没有 quality 字段，表示这一帧没有画面质量证据。');
  else if (grade === 0) setText($('#qualityNote'), '画面清晰，证据按 1.00 折算。');
  else if (grade === 1) setText($('#qualityNote'), '轻微平滑：证据折算 0.85，结论仍然有效。');
  else if (grade === 2) setText($('#qualityNote'), '明显磨皮/降噪：证据折算 0.50，命中门槛 +1。');
  else if (grade === -1) {
    // 最新后端（2026-12-04）把"判不了"和"偏小、仅供参考"分成两档：
    // face_tier=too_small 是 <90px 不做判定，small 是 90~159px 照常出分但标参考。
    const tier = q.face_tier || '';
    setText($('#qualityNote'),
      tier === 'small'
        ? '人脸 90~159px：照常出分，但分辨率偏低，结论仅供参考。'
        : tier === 'too_small'
          ? '人脸短边低于 90px：分辨率过低，本帧不做判定（不是「像真人」）。'
          : '本帧未做画面质量评估（人脸像素不足或通道未接入）。');
  }
  else setText($('#qualityNote'), '等待画面质量评估。');

  if (badgesBox) {
    badgesBox.replaceChildren();
    if (!has) {
      badgesBox.append(badge('无质量证据', 'badge-neutral', 'quality 字段缺席'));
    } else {
      if (grade >= 1) {
        badgesBox.append(badge(`画面已${grade >= 2 ? '明显' : '轻微'}磨皮/降噪`, grade >= 2 ? 'badge-warning' : 'badge-neutral', name));
      }
      if (q.face_tier === 'too_small') badgesBox.append(badge('分辨率过低，判定不可靠', 'badge-warning', '<90px 不送模型判定'));
      else if (q.face_tier === 'small' || q.small_face) badgesBox.append(badge('人脸偏小，仅供参考', 'badge-neutral', '90~159px 照常出分'));
      if (fused?.evidence === 'weak') badgesBox.append(badge('证据衰减', 'badge-warning', '本帧证据被衰减'));
      if (grade === 0 && !q.small_face && fused?.evidence !== 'weak') badgesBox.append(badge('画面清晰', 'badge-safe'));
      if (grade === -1 && !q.small_face && q.face_tier !== 'too_small' && q.face_tier !== 'small') badgesBox.append(badge('未评估', 'badge-neutral'));
    }
  }
}

/* ---------- 复核 ---------- */
function verdictText(v) {
  switch (v) {
    case 'ai': return { label: 'AI 合成', cls: 'ai', title: '复核判为 AI 合成', sub: '只升级不降级：可能把灰区/低区抬到 high。' };
    case 'human': return { label: '未见异常', cls: 'human', title: '复核未发现伪造痕迹', sub: '复核只升级不降级：不会撤销静止画面、非实时等其他证据。' };
    case 'uncertain': return { label: '不确定', cls: 'uncertain', title: '复核结论不确定', sub: '维持主链路的原结论，不做升降级。' };
    default: return { label: v ? String(v) : '—', cls: '', title: '复核结论', sub: '等待下一次复核。' };
  }
}

function flashRecheck() {
  const card = $('#recheckCard');
  if (!card) return;
  card.classList.remove('is-flash');
  // 强制重排以重启动画
  void card.offsetWidth;
  card.classList.add('is-flash');
  window.setTimeout(() => card.classList.remove('is-flash'), 1600);
}

function renderRecheck(frame) {
  const sid = frame?.sid || S.selectedSid;
  const r = frame?.recheck || (sid ? S.lastRecheck.get(sid) : null) || null;
  const fused = frame?.fused || null;
  const roundBadge = $('#recheckRound');
  const vBadge = $('#recheckVerdict');
  const kv = $('#recheckKv');
  const badgesBox = $('#recheckBadges');
  const hero = $('#recheckHero');
  const escalated = !!(fused?.recheck_escalated || r?.escalated);

  if (!r) {
    if (roundBadge) { roundBadge.className = 'badge badge-neutral'; setText(roundBadge, '未触发'); }
    if (vBadge) { vBadge.className = 'verdict-badge neutral'; setText(vBadge, '—'); }
    setText($('#recheckTitle'), '尚未复核');
    setText($('#recheckSub'), '仅在灰区触发，1–3 秒/次，只升级不降级。');
    if (kv) kv.hidden = true;
    if (badgesBox) badgesBox.replaceChildren();
    if (hero) hero.style.opacity = '';
    return;
  }

  const vt = verdictText(r.verdict);
  if (roundBadge) {
    roundBadge.className = `badge ${escalated ? 'badge-orange' : 'badge-info'}`;
    setText(roundBadge, isNum(r.round_id) ? `第 ${r.round_id} 轮` : '已复核');
    roundBadge.title = `round_id=${r.round_id ?? '?'} · 前端按 round_id 去重`;
  }
  if (vBadge) {
    vBadge.className = `verdict-badge ${vt.cls}`;
    setText(vBadge, vt.label);
  }
  setText($('#recheckTitle'), vt.title);
  setText($('#recheckSub'), r.note || vt.sub);
  if (kv) kv.hidden = false;
  setText($('#rPfake'), isNum(r.p_fake) ? fmt(r.p_fake, 3) : DASH);
  setText($('#rPbatch'), isNum(r.p_batch) ? fmt(r.p_batch, 3) : DASH);
  setText($('#rFrames'), isNum(r.frames) ? String(r.frames) : DASH);
  setText($('#rBackend'), r.backend || DASH);
  setText($('#rLatency'), isNum(r.latency_ms) ? `${Math.round(Number(r.latency_ms))} ms` : DASH);

  /* age_s：最新后端的复核结论自带年龄，超过 18s（face.recheck_stale_s）就该显示
     「已过期」而不是继续挂着旧结论。 */
  const age = isNum(r.age_s) ? Number(r.age_s) : null;
  const ageEl = $('#rAge');
  if (ageEl) {
    setText(ageEl, age === null ? DASH : `${age.toFixed(1)} s`);
    ageEl.style.color = age !== null && age > 18 ? 'var(--amber)' : '';
  }
  /* spsl：复核批次自带频域指纹（P1 高频/低频比、P4 块效应），是「翻拍/强降噪」的
     物理证据；z 是相对真人基线的 σ。 */
  const spslEl = $('#rSpsl');
  if (spslEl) {
    const z = r.spsl && r.spsl.z ? r.spsl.z : null;
    if (!z) {
      setText(spslEl, DASH);
      spslEl.title = '本批没有 spsl 指纹（复核未跑或帧太少）';
    } else {
      const p1 = isNum(z.P1_hf_lf) ? Number(z.P1_hf_lf) : null;
      const p4 = isNum(z.P4_blockiness) ? Number(z.P4_blockiness) : null;
      setText(spslEl, `P1 ${p1 === null ? DASH : p1.toFixed(1)}σ · P4 ${p4 === null ? DASH : p4.toFixed(1)}σ`);
      spslEl.title = `P1_hf_lf=${p1 ?? '?'}（高频偏低＝像翻拍/强降噪） · P4_blockiness=${p4 ?? '?'}（偏高＝像二次编码）`;
      spslEl.style.color = p1 !== null && p1 <= -2 ? 'var(--amber)' : '';
    }
  }

  if (badgesBox) {
    badgesBox.replaceChildren();
    if (escalated) badgesBox.append(badge('复核升级为高风险', 'badge-orange'));
    if (r.verdict === 'ai' && !escalated) badgesBox.append(badge('复核判 AI', 'badge-danger'));
    if (r.verdict === 'human') badgesBox.append(badge('未发现伪造痕迹', 'badge-safe'));
    if (r.verdict === 'human' && (fused?.level === 'high'
        || (Array.isArray(fused?.basis) && fused.basis.includes('static')))) {
      badgesBox.append(badge('不撤销静止/非实时判定', 'badge-neutral',
        '复核只升级不降级：human 不会撤销"画面静止/非实时"这条物理证据'));
    }
    if (age !== null && age > 18) badgesBox.append(badge(`复核已过期（${age.toFixed(0)}s 前）`, 'badge-warning', 'face.recheck_stale_s=18'));
    if (isNum(r.latency_ms) && Number(r.latency_ms) > 3000) badgesBox.append(badge('复核较慢', 'badge-neutral', '复核 1–3s 属正常，远超帧率节奏'));
  }
}

/* ---------- 语音 ---------- */
function renderAudio(frame) {
  const a = frame?.audio || null;
  // 麦克风接入失败时把原因常驻显示；否则每帧都会被"未接入"覆盖，用户看不到为什么
  if (AUD.error && (!a || !a.backend)) {
    audioShowError(AUD.error);
    return;
  }
  const backend = $('#audioBackend');
  const score = $('#audioScore');
  const ready = $('#audioReady');
  // 三态：①没有 audio 字段＝桌宠没送来声音轮次 ②有音频但 backend 空＝接了声音没接复核
  // ③backend=off＝音频模型没接 ④其余＝正常。原来 ① 和 ② 都写成「语音通道未接入」，
  // 与同一张卡上的正文「语音通道运行中」自相矛盾（2026-12-10 主人截图报的）。
  const hasAudio = !!a;
  const audioLive = hasAudio && !!a.backend;
  if (backend) {
    const off = !audioLive || a.backend === 'off';
    backend.className = `badge ${off ? 'badge-neutral' : 'badge-info'}`;
    let label;
    if (!hasAudio) label = '本场无音频证据';
    else if (!a.backend) label = '收到声音 · 未接复核';
    else if (a.backend === 'off') label = '音频模型未接入';
    else label = a.backend === 'recheck' ? '语音复核' : a.backend;
    setText(backend, label);
    backend.title = !hasAudio
      ? '本帧没有 audio 字段：桌宠没送来声音轮次（不在会议 / 麦克风未授权 / 桌宠没起）'
      : !a.backend
        ? 'audio.backend 为空：声音在采，但复核模型没接上，只报电平与波形'
        : `audio.backend = ${a.backend}`;
  }
  if (!a) {
    setText(score, DASH);
    setDash(score, true);
    setText($('#audioNote'), '这一帧没有音频证据：桌宠没送来声音轮次（不在会议 / 麦克风未授权 / 桌宠没起）。不代表「声音是真的」。');
    if (ready) { ready.className = 'badge badge-neutral'; setText(ready, '无数据'); }
    ['#aLevel', '#aPeak', '#aClip', '#aFlat', '#aVoice', '#aBuffer'].forEach((id) => setText($(id), DASH));
    const fill = $('#levelFill');
    if (fill) fill.style.width = '0%';
    const ar = $('#audioRecheck');
    if (ar) { ar.hidden = true; ar.replaceChildren(); }
    return;
  }
  setText(score, isNum(a.p_fake) ? fmt(a.p_fake, 3) : DASH);
  setDash(score, !isNum(a.p_fake));
  setText(
    $('#audioNote'),
    a.backend
      ? (a.note || (a.backend === 'off' ? '音频模型未接入，仅上报链路指标。' : '语音通道运行中。'))
      : '收到了声音，但没接上复核模型（backend 为空）：只报电平与波形，不出 p_fake。',
  );
  if (ready) {
    ready.className = `badge ${a.ready ? 'badge-safe' : 'badge-neutral'}`;
    setText(ready, a.ready ? '分析窗就绪' : '缓冲中');
    ready.title = isNum(a.buffered_s) ? `buffered_s=${a.buffered_s}` : '';
  }
  setText($('#aLevel'), isNum(a.level_dbfs) ? `${Number(a.level_dbfs).toFixed(1)} dBFS` : DASH);
  setText($('#aPeak'), isNum(a.peak) ? Number(a.peak).toFixed(3) : DASH);
  setText($('#aClip'), isNum(a.clip_ratio) ? fmtPct(a.clip_ratio, 2) : DASH);
  setText($('#aFlat'), isNum(a.flatness) ? Number(a.flatness).toFixed(3) : DASH);
  setText($('#aVoice'), isNum(a.voice_ratio) ? fmtPct(a.voice_ratio, 0) : DASH);
  setText($('#aBuffer'), isNum(a.buffered_s) ? `${Number(a.buffered_s).toFixed(1)} s` : DASH);

  const peakEl = $('#aPeak');
  if (peakEl) peakEl.style.color = isNum(a.peak) && Number(a.peak) >= 0.999 ? 'var(--amber)' : '';
  const clipEl = $('#aClip');
  if (clipEl) clipEl.style.color = isNum(a.clip_ratio) && Number(a.clip_ratio) > 0.01 ? 'var(--amber)' : '';

  const fill = $('#levelFill');
  if (fill) {
    const pct = isNum(a.level_dbfs) ? clamp(((Number(a.level_dbfs) + 60) / 60) * 100, 0, 100) : 0;
    fill.style.width = `${pct}%`;
  }

  const ar = $('#audioRecheck');
  if (ar) {
    const sub = a.recheck && typeof a.recheck === 'object' ? a.recheck : null;
    ar.replaceChildren();
    ar.hidden = !sub;
    if (sub) {
      const vt = verdictText(sub.verdict);
      const b = badge(`音频复核 · ${vt.label}${isNum(sub.p_fake) ? ` ${fmt(sub.p_fake, 3)}` : ''}`, sub.verdict === 'ai' ? 'badge-danger' : sub.verdict === 'human' ? 'badge-safe' : 'badge-neutral');
      ar.append(b);
      const extra = [];
      if (isNum(sub.seconds)) extra.push(`${Number(sub.seconds).toFixed(1)}s`);
      if (isNum(sub.windows)) extra.push(`${sub.windows} 窗`);
      if (isNum(sub.latency_ms)) extra.push(`${Math.round(Number(sub.latency_ms))}ms`);
      if (extra.length) ar.append(el('span', 'audio-recheck-note', extra.join(' · ')));
      if (sub.note) ar.title = sub.note;
      /* 2026-12-04 新增：音频证据轴（不看语义、不用权重，量声码器物理痕迹）。
         它只作证据，不单独定罪；state 与形态见 server/core/audio_evidence.py。 */
      const ev = sub.evidence && typeof sub.evidence === 'object' ? sub.evidence : null;
      if (ev) {
        const st = String(ev.state || 'unknown');
        // 2号 2026-12-11 P2-1：静音 / 白噪声会被 classify() 判成 vocoder_like，
        // 页面就会给一个「有合成痕迹」的结论——那是错的。音量低到这个程度时
        // 只配说「声音太小，不予判断」。
        // 判据优先用后端给的 ev.low_level（电平门落地后以它为准），
        // 没有就退回本地电平：-60 dBFS 以下基本等于没声音。
        const lvl = isNum(a.level_dbfs) ? Number(a.level_dbfs) : null;
        const tooQuiet = ev.low_level === true || (lvl !== null && lvl < -60);
        const label = tooQuiet
          ? '声音太小，不予判断'
          : ({ vocoder_strong: '声码器痕迹强', vocoder_like: '有合成痕迹', clean_human: '像正常录音', unknown: '不可判' }[st] || st);
        const f = ev.features || {};
        const flat = isNum(f.flatness) && !tooQuiet ? ` · flat ${Number(f.flatness).toFixed(2)}` : '';
        ar.append(badge(
          `音证 · ${label}${flat}`,
          tooQuiet ? 'badge-neutral' : st === 'vocoder_strong' ? 'badge-danger' : st === 'vocoder_like' ? 'badge-warning' : 'badge-neutral',
          tooQuiet
            ? `电平 ${lvl !== null ? lvl.toFixed(1) + ' dBFS' : '过低'}：低于判据下限，这一段的音色证据不参与判断（不是「像合成」）`
            : ((ev.reasons || []).join('；') || '音频证据轴'),
        ));
      }
    }
  }

  const hint = $('#audioHint');
  if (hint) {
    const thr = S.modelInfo?.fusion?.audio_ai_threshold;
    if (isNum(thr)) {
      const txt = Number(thr) > 1
        ? `当前定案门槛 audio_ai_threshold=${Number(thr)}：语音只展示，不参与融合。`
        : `当前定案门槛 audio_ai_threshold=${Number(thr)}：语音分达到门槛才会参与融合。`;
      setText(hint, txt);
    }
  }
}

/* ---------- 指标 ---------- */
function renderMetrics() {
  const sid = S.selectedSid;
  const frame = sid ? S.frames.get(sid) : null;
  const summary = sid ? findSummary(sid) : null;

  setText($('#mLatency'), frame && isNum(frame.latency_ms) ? fmtMs(frame.latency_ms) : DASH);
  setText($('#mFaceFps'), summary && isNum(summary.face_fps) ? `${Number(summary.face_fps).toFixed(1)} fps` : DASH);
  setText($('#mKbps'), summary ? fmtKbps(summary.kbps_in) : DASH);
  setText($('#mP50'), summary ? fmtMs(summary.latency_p50_ms) : DASH);
  setText($('#mP95'), summary ? fmtMs(summary.latency_p95_ms) : DASH);
  const contract = summary && isNum(summary.contract_errors) ? Math.round(Number(summary.contract_errors)) : null;
  setText($('#mContract'), contract === null ? DASH : String(contract));
  const contractEl = $('#mContract');
  if (contractEl) {
    contractEl.style.color = contract > 0 ? 'var(--amber)' : '';
    contractEl.title = summary?.last_contract_error || '';
  }

  if (summary) {
    const parts = [];
    if (isNum(summary.face_frames)) parts.push(`人脸帧 ${Math.round(summary.face_frames)}`);
    if (isNum(summary.faces_done)) parts.push(`有效 ${Math.round(summary.faces_done)}`);
    if (isNum(summary.faces_dropped)) parts.push(`丢弃 ${Math.round(summary.faces_dropped)}`);
    setText($('#metricsMeta'), parts.length ? parts.join(' · ') : '仅统计量');
  } else {
    setText($('#metricsMeta'), frame ? '实时帧' : '等待会话');
  }

  const grades = summary?.grades || {};
  const g = {
    0: Number(grades['0'] || 0),
    1: Number(grades['1'] || 0),
    2: Number(grades['2'] || 0),
  };
  const total = g[0] + g[1] + g[2];
  for (const k of [0, 1, 2]) {
    const bar = $(`#gradeBar${k}`);
    if (bar) bar.style.width = `${total ? (g[k] / total) * 100 : 0}%`;
    setText($(`#grade${k}`), String(g[k]));
  }
  setText($('#gradeTotal'), `${total} 帧`);
}

/* ---------- 事件流 ---------- */
function pushEvent(tone, html) {
  S.events.unshift({ t: Date.now(), tone, html });
  if (S.events.length > 60) S.events.length = 60;
  renderEvents();
}

function renderEvents() {
  const box = $('#eventList');
  if (!box) return;
  const toggle = $('#btnToggleEvents');
  if (!S.events.length) {
    box.innerHTML = '<li class="event-empty">等待事件 · 会话建立 / 告警 / 复核会出现在这里</li>';
    if (toggle) toggle.textContent = '展开全部';
    return;
  }
  const collapsed = !S.eventsExpanded && S.events.length > 6;
  const limit = collapsed ? 6 : 40;
  box.classList.toggle('is-collapsed', collapsed);
  box.innerHTML = S.events.slice(0, limit).map((e) => `<li class="event" data-tone="${esc(e.tone)}">
    <time>${esc(fmtHm(e.t))}</time><i></i><p>${e.html}</p>
  </li>`).join('');
  if (toggle) {
    toggle.hidden = S.events.length <= 6;
    toggle.textContent = collapsed ? `展开全部 (${S.events.length})` : '收起';
  }
}

/* ---------- 告警弹窗 ---------- */
function showGateAlert(sid, frame) {
  const fused = frame?.fused;
  if (!fused) return;
  const modal = $('#alertModal');
  if (!modal) return;
  S.alertSid = sid;
  setText($('#alertTime'), `${fmtHm(frame.t)} · ${sidShort(sid)}`);
  setText($('#alertConfidence'), fmt(fused.ema));
  const basis = Array.isArray(fused.basis) && fused.basis.length
    ? fused.basis.map((b) => ({ face: '人脸', audio: '语音', recheck: '重模型复核' }[b] || b)).join(' / ')
    : DASH;
  setText($('#alertBasis'), basis);
  const q = frame.face?.quality;
  setText($('#alertQuality'), fused.evidence === 'weak' && q ? `${qualityName(q)}（证据衰减）` : q ? qualityName(q) : DASH);
  const r = frame.recheck || (sid ? S.lastRecheck.get(sid) : null);
  setText($('#alertRecheck'), r ? `${verdictText(r.verdict).label}${isNum(r.p_fake) ? ` · ${fmt(r.p_fake, 3)}` : ''}` : '未触发复核');
  const single = $('#alertSingle');
  if (single) single.hidden = !fused.single_modal;
  if (modal.hidden) {
    modal.hidden = false;
    document.body.classList.add('no-scroll');
    pushEvent('alert', `会话 <b>${esc(sidShort(sid))}</b> 进入 gated 告警：置信 ${esc(fmt(fused.ema))}`);
    window.setTimeout(() => $('#btnAlertClose')?.focus(), 40);
  }
}

function closeAlert() {
  const modal = $('#alertModal');
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  if (!S.drawer) document.body.classList.remove('no-scroll');
}

/* ---------- 调试面板 ---------- */
function currentFrameForDebug() {
  let frame = S.selectedSid ? S.frames.get(S.selectedSid) : null;
  if (!frame) frame = S.frames.values().next().value || null;
  return frame;
}

function renderDebug() {
  if (!S.drawer || S.drawer.id !== 'debugDrawer') return;
  const frame = currentFrameForDebug();
  const frameEl = $('#debugFrame');
  const metaEl = $('#debugFrameMeta');
  if (frameEl) {
    frameEl.textContent = frame ? JSON.stringify(frame, null, 2) : '（尚未收到该会话的帧）';
  }
  if (metaEl) {
    if (frame) {
      const gaps = frame.face?.seq_gap ? ' · seq_gap=true（上一帧被服务端丢弃）' : '';
      metaEl.textContent = `sid=${frame.sid} · seq=${frame.seq ?? '?'} · t=${fmtClock(frame.t)} · latency=${frame.latency_ms ?? '?'}ms${gaps}`;
    } else {
      metaEl.textContent = '尚未收到帧';
    }
  }
  const summary = S.selectedSid ? findSummary(S.selectedSid) : null;
  const sessionEl = $('#debugSession');
  if (sessionEl) sessionEl.textContent = summary ? JSON.stringify(summary, null, 2) : '（未选择会话 / 无统计）';
  const sessionMeta = $('#debugSessionMeta');
  if (sessionMeta) {
    sessionMeta.textContent = summary
      ? `sid=${summary.sid} · duration_s=${summary.duration_s ?? '?'} · grades=${JSON.stringify(summary.grades || {})}`
      : '未选择会话';
  }
  const modelEl = $('#debugModel');
  if (modelEl) modelEl.textContent = S.modelInfo ? JSON.stringify(S.modelInfo, null, 2) : '（尚未加载 /api/model-info）';
  const healthEl = $('#debugHealth');
  if (healthEl) {
    healthEl.textContent = S.health
      ? JSON.stringify({ ...S.health, _probe: { ms: S.healthMs, error: S.healthErr, at: S.healthAt } }, null, 2)
      : `（尚未加载 /healthz）\n${S.healthErr || ''}`;
  }
  renderDebugWs();
}

function renderDebugWs() {
  const elWs = $('#debugWs');
  if (!elWs) return;
  const host = effectiveBase() || location.origin;
  const head = [
    `endpoint : ${redactUrl(wsUrl())}`,
    `state    : ${S.ws.state}${S.ws.degraded ? ' (degraded)' : ''}`,
    `attempts : ${S.ws.attempts}   everOpen: ${S.ws.everOpen}`,
    `lastMsg  : ${S.ws.lastAt ? fmtClock(S.ws.lastAt) : '—'}`,
    `host     : ${host}`,
    '—'.repeat(36),
  ].join('\n');
  elWs.textContent = `${head}\n${S.ws.log.map((l) => `${fmtHm(l.t)}  ${l.text}`).join('\n') || '(no logs)'}`;
}

function switchDebugTab(name) {
  S.debugTab = name;
  for (const tab of $$('.tab[data-debug-tab]')) tab.classList.toggle('is-active', tab.dataset.debugTab === name);
  for (const pane of $$('.debug-pane')) pane.classList.toggle('is-active', pane.dataset.pane === name);
  renderDebug();
}


/* ==========================================================================
 * 03 · 页面：历史 / 系统 / 设置 / 活体（监控触发） / 演示引擎 / Toast
 * ========================================================================== */

/* ---------- Toast ---------- */
function toast(text, tone = 'info', ttl = 4600) {
  const box = $('#toasts');
  if (!box) return;
  const node = el('div', 'toast');
  node.dataset.tone = tone;
  const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  icon.setAttribute('class', 'ico');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#${ICONS[tone] || ICONS.info}`);
  icon.append(use);
  node.append(icon, el('p', '', text));
  const close = el('button', '', '×');
  close.type = 'button';
  close.setAttribute('aria-label', '关闭提示');
  close.addEventListener('click', () => removeToast(node));
  node.append(close);
  box.append(node);
  window.setTimeout(() => removeToast(node), ttl);
}

function removeToast(node) {
  if (!node || !node.isConnected) return;
  node.classList.add('is-out');
  window.setTimeout(() => node.remove(), 260);
}

/* ---------- 抽屉 ---------- */
function openDrawer(target) {
  const node = typeof target === 'string' ? $(target) : target;
  if (!node) return;
  if (S.drawer && S.drawer !== node) closeDrawer(S.drawer, true);
  node.hidden = false;
  S.drawer = node;
  const scrim = $('#scrim');
  if (scrim) scrim.hidden = false;
  document.body.classList.add('no-scroll');
  requestAnimationFrame(() => node.classList.add('is-open'));
  if (node.id === 'debugDrawer') {
    renderDebug();
    switchDebugTab(S.debugTab);
  }
}

function closeDrawer(node = S.drawer, instant = false) {
  if (!node) return;
  node.classList.remove('is-open');
  if (S.drawer === node) S.drawer = null;
  if (instant) node.hidden = true;
  else window.setTimeout(() => { if (!node.classList.contains('is-open')) node.hidden = true; }, 260);
  const alertOpen = !$('#alertModal')?.hidden;
  if (!S.drawer && !alertOpen) {
    const scrim = $('#scrim');
    if (scrim) scrim.hidden = true;
    document.body.classList.remove('no-scroll');
  }
}

function closeAllDrawers() {
  for (const d of $$('.drawer')) {
    if (!d.hidden) closeDrawer(d, true);
  }
  S.drawer = null;
  const scrim = $('#scrim');
  if (scrim) scrim.hidden = true;
  if ($('#alertModal')?.hidden) document.body.classList.remove('no-scroll');
}

/* ---------- 历史回看 ---------- */
// 2号 20:08 P1-12：counters 五个计数做一行 chips。
// 口径统一：null / 缺席 → 灰「—」，0 → 灰「0」（不是"没有这回事"，是"这一场真的是 0"），
// 非 0 → 高亮，且 no_face_upstream>0 时单独给一句人话。
const COUNTER_META = [
  ['face_frames', '帧', '本场收到的画面帧数（counters.face_frames）'],
  ['no_result', '无结论', '上游复核没给出结论的帧数（counters.no_result）'],
  ['too_small', '脸太小', '人脸太小没有送复核的帧数（counters.too_small）'],
  ['patch_noface', '补丁没脸', '判定头连续在补丁里检不到脸（counters.patch_noface）'],
  ['no_face_upstream', '上游没脸', '上游 2102「未检测到人脸」次数（counters.no_face_upstream）'],
  ['degraded', '磨皮帧', '被判为重度磨皮/降噪、不给分的帧数（counters.degraded）'],
  ['upstream_timeout', '上游超时', '上游复核超时次数（已排除 2102 没脸，counters.upstream_timeout）'],
  ['silent_skips', '静音跳过', '整段静音被跳过的次数（counters.silent_skips）'],
];
function counterItems(cnt, misalign) {
  const c = cnt && typeof cnt === 'object' ? cnt : null;
  const out = COUNTER_META.map(([key, label, title]) => {
    const raw = c ? c[key] : null;
    const n = typeof raw === 'number' && isFinite(raw) ? raw : null;
    return {
      key, label, n,
      text: `${label} ${n == null ? '—' : fmtInt(n)}`,
      tone: n ? 'warning' : 'neutral',
      title: n == null ? `${title}；本行没有这个字段` : title,
    };
  });
  // 第六枚：静音被闸门跳过的次数。只在 >0 时出现 —— 一行七枚太挤，
  // 而且 0 的时候它不提供任何信息（1号 e506fa8 加进 counters 的）。
  const sk = c && typeof c.silent_skips === 'number' ? c.silent_skips : null;
  if (sk) {
    out.push({
      key: 'silent_skips', label: '静音跳过', n: sk,
      text: `静音跳过 ${fmtInt(sk)}`,
      tone: 'warning',
      title: '静音被闸门跳过的次数（counters.silent_skips）——这些帧根本没进判定',
    });
  }
  if (misalign === true) {
    out.push({ key: 'frame_misalign', label: '框错位', n: 1, text: '疑似框错位', tone: 'danger', title: 'frame_misalign=true：上游说补丁里没脸，但本地判定头认为补丁里有脸 —— 框取和画面坐标系可能不一致，不是"窗口里没人"' });
  }
  return out;
}
function counterChipsHTML(cnt, misalign) {
  const items = counterItems(cnt, misalign);
  const chips = items.map((it) => `<span class="rc${it.n ? ' rc-on' : ''}${it.key === 'frame_misalign' ? ' rc-bad' : ''}" title="${esc(it.title)}">${esc(it.text)}</span>`).join('');
  const nfu = items.find((x) => x.key === 'no_face_upstream');
  const hint = misalign === true
    ? '<div class="cell-mute">框和画面坐标系疑似对不上（不是没人脸）——上游说补丁里没脸，本地判定头却说有脸。</div>'
    : (nfu && nfu.n ? '<div class="cell-mute">靶子窗口里没找到人脸 —— 先确认选中的窗口里有人，别选会议详情页 / 空白页。</div>' : '');
  return `<div class="reason-chips">${chips}</div>${hint}`;
}

// 「结论」列：账本 level 只有 high / grey / low / null 四种。
// null 不能显示成「正常」——它的意思是这一场没有任何一路给出过结论。
function historyLevelCell(level) {
  const v = String(level || '').toLowerCase();
  const map = { high: ['高危', 'hl-high'], grey: ['可疑', 'hl-grey'], low: ['正常', 'hl-low'] };
  const hit = map[v];
  if (!hit) return `<span class="hl-badge hl-none" title="这一场没有任何一路给出过结论">—</span>`;
  return `<span class="hl-badge ${hit[1]}">${hit[0]}</span>`;
}

// 1号 18:21：历史回看第 4 格要读 /api/stats 的 totals.heavy_ratio（整窗聚合），
// 不能拿「最近 10 行各会话的算术平均」——10 行里混着 3 秒的会话，均值会被带偏。
// 20 秒缓存一次，免得跟着 2 秒轮询反复打接口。
let _heavyCache = { v: null, at: 0 };
function fetchStatsHeavyRatio() {
  const fresh = Date.now() - _heavyCache.at < 20000;
  if (fresh) {
    if (_heavyCache.v != null) setText($('#hsDegraded'), fmtPct(_heavyCache.v, 1));
    return;
  }
  getJSONRetry('/api/stats?range=week', 15000, 3).then(({ data }) => {
    const t = (data && data.totals) || {};
    const v = isNum(t.heavy_ratio) ? Number(t.heavy_ratio) : null;
    _heavyCache = { v, at: Date.now() };
    // null 时保留 renderHistory 里算出来的行均值，不把有数的格子清成「—」
    if (v != null) setText($('#hsDegraded'), fmtPct(v, 1));
  }).catch(() => { _heavyCache.at = Date.now(); });
}

function renderHistory() {
  const recent = S.sessions.recent || [];
  setText($('#hsCount'), String(recent.length));

  const durations = recent.map((s) => s.duration_s).filter(isNum).map(Number);
  const fps = recent.map((s) => s.face_fps).filter(isNum).map(Number);
  // 1号 17:16：看板显示 heavy_ratio（grade2 重降级占比），degraded_ratio 只在没有
  // heavy 数据时才拿来顶一下，免得旧账本那几行全是「—」。
  const heavy = recent.map((s) => (s.heavy_ratio != null ? s.heavy_ratio : s.degraded_ratio))
    .filter(isNum).map(Number);
  setText($('#hsDuration'), durations.length ? fmtDuration(durations.reduce((a, b) => a + b, 0) / durations.length) : DASH);
  // 平均帧率按「Σ帧数 / Σ时长」加权：账本那几条纯音频会话 face_frames=0，
  // 用各行 fps 的算术平均会让 3 秒的会话和 60 秒的同权，把平均值压到接近 0。
  const allFrames = recent.map((s) => s.face_frames).filter(isNum).map(Number);
  const allDur = recent.map((s) => s.duration_s).filter(isNum).map(Number);
  let fpsWeighted = null;
  if (recent.length && allFrames.length === recent.length && allDur.length === recent.length) {
    const sumF = allFrames.reduce((a, b) => a + b, 0);
    const sumD = allDur.reduce((a, b) => a + b, 0);
    fpsWeighted = sumD > 0 ? sumF / sumD : null;
  } else if (fps.length) {
    fpsWeighted = fps.reduce((a, b) => a + b, 0) / fps.length;
  }
  setText($('#hsFps'), fpsWeighted == null ? DASH : `${fpsWeighted.toFixed(1)} fps`);
  setText($('#hsDegraded'), heavy.length ? fmtPct(heavy.reduce((a, b) => a + b, 0) / heavy.length, 1) : DASH);
  // 1号 18:21：这格应该读 /api/stats 的 totals.heavy_ratio（整窗聚合），
  // 而不是「最近 10 行各会话的算术平均」——10 行里有 3 秒的会话会把均值带偏。
  // 先按老办法算出来显示，账本数据到了再覆盖，取不到就保持原值。
  fetchStatsHeavyRatio();

  const body = $('#historyBody');
  const table = $('#historyTable');
  const empty = $('#historyEmpty');
  if (!body) return;
  if (!recent.length) {
    body.innerHTML = '';
    if (table) table.style.display = 'none';
    if (empty) empty.classList.add('is-on');
    return;
  }
  if (table) table.style.display = '';
  if (empty) empty.classList.remove('is-on');
  body.innerHTML = recent.map((s) => {
    const grades = s.grades || {};
    const g0 = Number(grades['0'] || 0);
    const g1 = Number(grades['1'] || 0);
    const g2 = Number(grades['2'] || 0);
    const total = g0 + g1 + g2;
    const rounds = recheckRounds(s);
    const contract = isNum(s.contract_errors) ? Math.round(Number(s.contract_errors)) : 0;
    return `<tr data-sid="${esc(s.sid)}" title="点击查看完整字段">
      <td><span class="cell-sid">${esc(s.sid)}</span></td>
      <td>${historyLevelCell(s.level)}</td>
      <td class="cell-num">${esc(fmtDuration(s.duration_s))}</td>
      <td class="cell-num">${isNum(s.face_fps) ? `${Number(s.face_fps).toFixed(1)} fps` : DASH}</td>
      <td class="cell-num">${esc(fmtInt(s.faces_done))} <span class="cell-mute">/ ${esc(fmtInt(s.faces_dropped))}</span></td>
      <td class="cell-num">${esc(fmtMs(s.latency_p50_ms))} <span class="cell-mute">/ ${esc(fmtMs(s.latency_p95_ms))}</span></td>
      <td class="cell-num">${esc(fmtKbps(s.kbps_in))}</td>
      <td>
        <span class="cell-grade">
          <span class="mini-stack" title="清晰 ${g0} · 轻微平滑 ${g1} · 明显磨皮 ${g2}">
            <i class="g0" style="width:${total ? (g0 / total) * 100 : 0}%"></i>
            <i class="g1" style="width:${total ? (g1 / total) * 100 : 0}%"></i>
            <i class="g2" style="width:${total ? (g2 / total) * 100 : 0}%"></i>
          </span>
          <span class="cell-num">${esc(fmtPct(heavyFromGrades(s.grades, s.heavy_ratio), 0))}</span>
        </span>
      </td>
      <td class="cell-num" style="${contract > 0 ? 'color:var(--amber)' : ''}">${contract}</td>
      <td class="cell-num">${rounds === null ? DASH : rounds}</td>
      <td class="arrow-cell"><svg class="ico ico-sm"><use href="#i-chevron"/></svg></td>
    </tr>`;
  }).join('');
}

function detailCell(label, value, dash = false) {
  return `<div class="detail-cell"><span>${esc(label)}</span><strong class="${dash ? 'is-dash' : ''}">${esc(value)}</strong></div>`;
}

function openSessionDrawer(sid, _hydrated) {
  const s = findSummary(sid);
  if (!s) { toast('没有这个会话的统计', 'warn'); return; }
  // /api/sessions 的 recent 行进进程内摘要，带 reason 但不带 no_face_upstream
  // 这些账本字段。抽屉要用它们，就按需补一次账本（只有打开抽屉才请求，不跟着轮询）。
  if (!_hydrated && s.no_face_upstream == null) {
    getJSONRetry('/api/stats/sessions?limit=10', 15000, 3).then(({ data }) => {
      const it = ((data && data.items) || []).find((x) => x && x.sid === sid);
      if (!it) return;
      const led = ledgerToRecent(it);
      if (!led) return;
      Object.keys(led).forEach((k) => { if (s[k] == null || k === 'reason') s[k] = led[k]; });
      if (data && data.note) S.ledgerNote = String(data.note);
      openSessionDrawer(sid, true);
    }).catch(() => { /* 补不到就按现有字段显示，不弹错 */ });
  }
  // 抽屉第一次渲染时 note 可能还没拿到，补一次（拿到了就不重复请求）
  if (!S.ledgerNote) {
    getJSONRetry('/api/stats/sessions?limit=1', 15000, 3).then(({ data }) => {
      if (data && data.note) S.ledgerNote = String(data.note);
    }).catch(() => {});
  }
  S.sessionJson = s;
  const live = S.sessions.live.some((x) => x.sid === sid);
  const grades = s.grades || {};
  const g0 = Number(grades['0'] || 0);
  const g1 = Number(grades['1'] || 0);
  const g2 = Number(grades['2'] || 0);
  const total = g0 + g1 + g2;
  const bar = (n, cls) => `<div class="grade-detail-row"><span>${cls === 'g0' ? '清晰' : cls === 'g1' ? '轻微平滑' : '明显磨皮'}</span><div class="grade-detail-track"><i class="${cls}" style="width:${total ? (n / total) * 100 : 0}%"></i></div><b>${n}</b></div>`;

  const fields = [
    ['duration_s', '存活时长', fmtDuration(s.duration_s)],
    ['face_fps', '人脸帧率', isNum(s.face_fps) ? `${Number(s.face_fps).toFixed(2)} fps` : DASH],
    ['face_frames', '收到人脸帧', fmtInt(s.face_frames)],
    ['audio_frames', '收到音频包', fmtInt(s.audio_frames)],
    ['faces_done', '有效结论', fmtInt(s.faces_done)],
    ['faces_dropped', '被丢弃', fmtInt(s.faces_dropped)],
    ['faces_no_result', '无结论调用', fmtInt(s.faces_no_result)],
    ['faces_too_small', '脸太小未判定', fmtInt(s.faces_too_small)],
    ['small_face_frames', '小脸帧', fmtInt(s.small_face_frames)],
    ['grade_skipped', '未评估帧', fmtInt(s.grade_skipped)],
    ['sharpened_frames', '锐化帧', fmtInt(s.sharpened_frames)],
    ['bytes_in', '入流量', isNum(s.bytes_in) ? `${(Number(s.bytes_in) / 1048576).toFixed(2)} MiB` : DASH],
    ['kbps_in', '入带宽', fmtKbps(s.kbps_in)],
    ['audio_kbps', '音频码率', fmtKbps(s.audio_kbps)],
    ['latency_p50_ms', '延迟 P50', fmtMs(s.latency_p50_ms)],
    ['latency_p95_ms', '延迟 P95', fmtMs(s.latency_p95_ms)],
    ['contract_errors', '契约错误', fmtInt(s.contract_errors)],
    ['heavy_ratio', '重降级占比（grade2）', fmtPct(heavyFromGrades(s.grades, s.heavy_ratio), 1)],
    ['degraded_ratio', '≥1 档占比（旧口径，本链路常态≈100%）', fmtPct(s.degraded_ratio, 1)],
    ['gen_calls', '判定头调用', fmtInt(s.gen_calls)],
    ['gen_gate_noface', '补丁无脸次数', fmtInt(s.gen_gate_noface)],
    ['patch_px_median', '补丁中位边长', s.patch_px_median == null ? DASH : `${fmtInt(s.patch_px_median)} px`],
    ['no_face_upstream', '上游没脸（2102）', fmtInt(s.no_face_upstream)],
    ['no_face_upstream_tiny', '其中脸太小（⊂2102）', fmtInt(s.no_face_upstream_tiny)],
    ['faces_no_result', '无结论帧', fmtInt(s.faces_no_result)],
    ['small_face_frames', '人脸过小帧', fmtInt(s.small_face_frames)],
  ];

  // 1号 17:5x 起把 reason 落进账本，这里给一句话解释「为什么是这条结论」，
  // 3号 复盘 BUG-7 时不用再翻日志。
  const REASON_LABEL = {
    no_frames: '一帧都没收到（采集端没连上）',
    face_too_small: '人脸太小，整段被判降级',
    patch_no_face: '判定头连续在补丁里检不到脸',
    no_result: '上游没给结论（没人脸 / 拒收 / 超时）',
    too_few_frames: '有效帧还不够 3 帧',
    recheck_failed: '复核服务连不上',
    ok: '正常出结论',
  };
  const reason = s.reason || null;
  const nfuRow = s.no_face_upstream;
  const nfuTiny = s.no_face_upstream_tiny;
  const nfNr = s.faces_no_result;
  // no_result 是个抽屉。1号 18:00 起账本把「上游没脸」拆成两层，注意是**包含关系**：
  //   no_face_upstream      上游 2102 说没脸（总数）
  //   no_face_upstream_tiny 2102 里「检到了脸但太小」那部分（⊂ 上面，不能相加）
  // 4号 18:37 专门纠正过：相加会把「补丁太小」数两遍。
  let reasonHint = '';
  if (reason === 'no_result') {
    const bits = [];
    const nfuN = isNum(nfuRow) ? Number(nfuRow) : 0;
    const tinyN = isNum(nfuTiny) ? Number(nfuTiny) : 0;
    if (nfuN > 0) {
      bits.push(tinyN > 0
        ? `上游 2102「未检测到人脸」${fmtInt(nfuN)} 次（其中 ${fmtInt(tinyN)} 次是脸太小）`
        : `上游 2102「未检测到人脸」${fmtInt(nfuN)} 次`);
    } else if (tinyN > 0) {
      bits.push(`上游认为人脸太小 ${fmtInt(tinyN)} 次`);
    }
    if (isNum(nfNr) && Number(nfNr) > 0) bits.push(`无结论帧共 ${fmtInt(nfNr)} 帧`);
    if (bits.length) {
      // 「多数是脸太小」= 脸太小占到 2102 的一半以上（不是两份数字比大小）
      const tinyMost = nfuN > 0 && tinyN / nfuN > 0.5;
      const hasSplit = nfuN > 0 || tinyN > 0;
      // 只有帧数、没有拆分成因时不下「多数是…」的结论，免得替后端猜
      const tail = hasSplit
        ? (tinyMost ? ' —— 多数是脸太小，把窗口放大或让人靠近镜头。' : ' —— 多数是没人脸，不是超时。')
        : '。';
      reasonHint = `<div class="cell-mute">其中${bits.join('、')}${tail}</div>`;
    }
  }
  const reasonBlock = reason
    ? `<div class="reason-line">
         <span class="badge ${reason === 'ok' ? 'badge-safe' : 'badge-warn'}">${esc(reason)}</span>
         <b>${esc(REASON_LABEL[reason] || reason)}</b>
       </div>${reasonHint}`
    : '<div class="cell-mute">这条会话没有 reason（18:10 之前关闭的老行）。</div>';

  const recheckObj = s.recheck && typeof s.recheck === 'object' ? s.recheck : null;
  const audioRecheck = s.audio_recheck && typeof s.audio_recheck === 'object' ? s.audio_recheck : null;

  const html = `
    <div class="session-head">
      <span class="sid">${esc(s.sid)}</span>
      <span class="badge ${live ? 'badge-safe' : 'badge-neutral'}">${live ? '在场' : '已结束'}</span>
      <span class="badge badge-neutral">${esc(fmtDuration(s.duration_s))}</span>
    </div>
    <section class="session-section">
      <h4>链路统计 <span>/api/sessions summary</span></h4>
      <div class="detail-grid">
        ${fields.map(([k, label, v]) => detailCell(`${label} · ${k}`, v, v === DASH)).join('')}
      </div>
    </section>
    <section class="session-section">
      <h4>为什么是这个结论 <span>reason</span></h4>
      ${reasonBlock}
      ${counterChipsHTML(s.counters, s.frame_misalign)}
    </section>
    <section class="session-section">
      <h4>退化档位分布 <span>grades · 共 ${total} 帧</span></h4>
      <div class="grade-detail">${bar(g0, 'g0')}${bar(g1, 'g1')}${bar(g2, 'g2')}</div>
    </section>
    <section class="session-section">
      <h4>复核统计 <span>recheck</span></h4>
      ${recheckObj ? `<pre class="json-mini">${esc(JSON.stringify(recheckObj, null, 2))}</pre>` : '<div class="cell-mute" style="font-size:10px">本会话没有复核统计（recheck 缺席）。</div>'}
    </section>
    <section class="session-section">
      <h4>音频复核统计 <span>audio_recheck</span></h4>
      ${audioRecheck ? `<pre class="json-mini">${esc(JSON.stringify(audioRecheck, null, 2))}</pre>` : '<div class="cell-mute" style="font-size:10px">本会话没有音频复核统计。</div>'}
    </section>
    <section class="session-section">
      <h4>最后一条契约错误 <span>last_contract_error</span></h4>
      ${s.last_contract_error ? `<div class="contract-error">${esc(s.last_contract_error)}</div>` : '<div class="cell-mute" style="font-size:10px">没有契约错误。</div>'}
    </section>
    ${S.ledgerNote ? `<section class="session-section">
      <h4>字段说明 <span>note · 来自 /api/stats/sessions</span></h4>
      <div class="cell-mute" style="font-size:10.5px;line-height:1.7">${esc(S.ledgerNote)}</div>
    </section>` : ''}`;

  const body = $('#sessionDetail');
  if (body) body.innerHTML = html;
  setText($('#sessionTitle'), `会话 ${sidShort(sid, 20)}`);
  setText($('#sessionFootSid'), sid);
  openDrawer('#sessionDrawer');
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板', 'ok', 2200);
  } catch {
    toast('复制失败：浏览器拒绝剪贴板访问', 'warn');
  }
}

/* ---------- 系统信息 ---------- */
function renderSystem() {
  renderHealthCard();
  renderBackends();
  renderFusion();
  renderSelfCheck();
}

function renderHealthCard() {
  const h = S.health;
  const badgeEl = $('#healthBadge');
  const ring = $('#healthRing');
  const ringText = $('#healthRingText');
  if (badgeEl) {
    badgeEl.className = `badge ${h?.ok ? 'badge-safe' : S.healthErr ? 'badge-danger' : 'badge-neutral'}`;
    setText(badgeEl, h?.ok ? '在线' : S.healthErr ? '离线' : '检测中');
  }
  if (ring) {
    ring.dataset.ok = h?.ok ? 'true' : 'false';
  }
  setText(ringText, h?.ok ? 'OK' : S.healthErr ? 'ERR' : '—');
  setText($('#healthTitle'), h?.ok ? '服务在运行' : S.healthErr ? '无法连接服务' : '正在探测 /healthz');
  setText($('#healthSub'), h?.ok
    ? `只监听本机回环 · 探测延迟 ${S.healthMs ?? '—'} ms · REST 无鉴权`
    : S.healthErr || '服务未响应，或页面跨源被浏览器拦截。');
  setText($('#hVersion'), h?.version || DASH);
  setText($('#hUptime'), h ? fmtUptime(h.uptime_s) : DASH);
  setText($('#hSessions'), h ? String(h.sessions ?? DASH) : DASH);
  setText($('#hFace'), h?.face_backend || DASH);
  setText($('#hRecheck'), h?.recheck_backend || DASH);
  setText($('#hAudioRecheck'), h?.audio_recheck_backend || DASH);
}

function backendBlock(title, obj, fallbackName) {
  const available = obj ? obj.available !== false : false;
  const backend = obj?.backend || fallbackName || '—';
  const reason = obj?.reason || '';
  const info = obj?.info && typeof obj.info === 'object' ? obj.info : null;
  const config = obj?.config && typeof obj.config === 'object' ? obj.config : null;
  return `<div class="backend-block">
    <div class="backend-hd">
      <strong>${esc(title)}</strong>
      <span class="badge ${available ? 'badge-safe' : 'badge-neutral'}">${available ? 'available' : 'unavailable'}</span>
    </div>
    <div class="backend-kv">
      <div><dt>backend</dt><dd>${esc(backend)}</dd></div>
      <div><dt>reason</dt><dd title="${esc(reason)}">${esc(reason || '—')}</dd></div>
    </div>
    ${info ? `<div class="face-info">${Object.entries(info).map(([k, v]) => `<div><dt>${esc(k)}</dt><dd title="${esc(typeof v === 'object' ? JSON.stringify(v) : v)}">${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</dd></div>`).join('')}</div>` : ''}
    ${config ? `<details class="backend-config"><summary>config</summary><pre>${esc(JSON.stringify(config, null, 2))}</pre></details>` : ''}
    ${reason ? `<div class="backend-reason">${esc(reason)}</div>` : ''}
  </div>`;
}

function renderBackends() {
  const box = $('#backendGrid');
  if (!box) return;
  const mi = S.modelInfo;
  const demoBadge = $('#modelDemoBadge');
  if (demoBadge) demoBadge.hidden = !mi?.demo_scores;
  if (!mi) {
    box.innerHTML = `<div class="backend-block" style="grid-column:1/-1">
      <div class="backend-hd"><strong>尚未加载模型信息</strong><span class="badge badge-neutral">no data</span></div>
      <div class="backend-reason">${esc(S.modelErr || '请检查 /api/model-info 是否可达。')}</div>
    </div>`;
    return;
  }
  box.innerHTML = [
    backendBlock('人脸通道', mi.face, S.health?.face_backend),
    backendBlock('语音通道', mi.audio, S.health?.audio_recheck_backend),
    backendBlock('复核通道', mi.recheck, S.health?.recheck_backend),
  ].join('');
}

function updateFusionUi() {
  updateGaugeThresholds();
  renderFusion();
}

function renderFusion() {
  const p = fusionParams();
  const paramsBox = $('#fusionParams');
  if (paramsBox) {
    const defs = [
      ['ema_alpha', 'EMA 平滑系数', p.ema_alpha],
      ['enter_p', '进入告警阈值', p.enter_p],
      ['exit_p', '退出告警阈值', p.exit_p],
      ['enter_hits', '需要连续命中', p.enter_hits],
      ['cooldown_s', '告警冷却', p.cooldown_s],
      ['protocol', '协议版本', null],
    ];
    paramsBox.innerHTML = defs.map(([k, label, v]) => {
      if (k === 'protocol') {
        return `<div class="fusion-param"><span>${k}</span><strong>${esc(S.modelInfo?.protocol || S.health?.version || '0.2')}</strong></div>`;
      }
      return `<div class="fusion-param" title="${esc(label)}"><span>${k} · ${esc(label)}</span><strong>${v === null ? DASH : v}</strong></div>`;
    }).join('');
  }

  const exitMarker = $('#fusionExit');
  const enterMarker = $('#fusionEnter');
  const low = $('.zone-low');
  const grey = $('.zone-grey');
  const high = $('.zone-high');
  if (p.exit_p !== null && p.enter_p !== null && p.exit_p <= p.enter_p) {
    const exitPct = clamp(p.exit_p * 100, 0, 100);
    const enterPct = clamp(p.enter_p * 100, 0, 100);
    if (low) low.style.width = `${exitPct}%`;
    if (grey) grey.style.width = `${Math.max(0, enterPct - exitPct)}%`;
    if (high) high.style.width = `${Math.max(0, 100 - enterPct)}%`;
    if (exitMarker) {
      exitMarker.style.left = `${exitPct}%`;
      const val = exitMarker.querySelector('span');
      if (val) val.textContent = p.exit_p.toFixed(2);
    }
    if (enterMarker) {
      enterMarker.style.left = `${enterPct}%`;
      const val = enterMarker.querySelector('span');
      if (val) val.textContent = p.enter_p.toFixed(2);
    }
  }
  const explain = $('#fusionExplain');
  if (explain) {
    if (p.enter_p === null) {
      explain.innerHTML = '融合参数尚未加载。<code>/api/model-info</code> 返回 <code>fusion</code> 后，这里会解释「为什么 0.78 还不报警」。';
    } else {
      const alpha = p.ema_alpha === null ? 'α' : p.ema_alpha;
      explain.innerHTML = `<b>0.78 为什么不报警？</b> 因为没到 <code>enter_p=${p.enter_p.toFixed(2)}</code>。EMA 按 α=${esc(alpha)} 平滑；<code>${p.exit_p !== null ? `低于 exit_p=${p.exit_p.toFixed(2)}` : '低于退出阈值'}</code> 后才退出告警，进入灰区后要连续 <b>${esc(p.enter_hits ?? '—')}</b> 次命中才升级。这些判断全部在服务端完成。`;
    }
  }
}

const SELFCHECK_DEFS = [
  { key: 'health', method: 'GET', path: '/healthz', contract: 'ok', desc: '服务存活、版本、当前会话数、各路后端' },
  { key: 'model', method: 'GET', path: '/api/model-info', contract: 'ok', desc: '模型 / 后端 / 融合参数（页面加载时取一次）' },
  { key: 'sessions', method: 'GET', path: '/api/sessions', contract: 'ok', desc: '在场会话 + 最近结束会话的统计' },
  { key: 'session', method: 'GET', path: '/api/sessions/{sid}', contract: 'pending', desc: '单个会话详情（可选，服务端待实现）' },
  { key: 'view', method: 'WS', path: '/ws/view', contract: 'pending', desc: '只读实时结果订阅（前端主通道）' },
  { key: 'capture', method: 'WS', path: '/ws/session', contract: 'locked', desc: '采集端专用自定义二进制上行，浏览器不连接' },
];

function probeBadge(state, note) {
  const map = {
    ok: ['通过', 'badge-safe'],
    fail: ['失败', 'badge-danger'],
    unknown: ['未探测', 'badge-neutral'],
    pending: ['待实现', 'badge-warning'],
    skip: ['跳过', 'badge-neutral'],
    locked: ['不探测', 'badge-neutral'],
    demo: ['演示', 'badge-info'],
  };
  const [text, cls] = map[state] || map.unknown;
  const b = badge(text, cls);
  if (note) b.title = note;
  return b;
}

function contractBadge(kind) {
  if (kind === 'ok') return badge('✅ 已实现', 'badge-safe');
  if (kind === 'pending') return badge('⏳ 待实现', 'badge-warning');
  return badge('🔒 不可用', 'badge-neutral');
}

function selfcheckState(def) {
  const row = S.selfcheck.rows[def.key];
  if (row) return row;
  if (def.contract === 'locked') return { state: 'locked', note: '采集端专用' };
  if (cfg.demo) return { state: 'demo', note: '演示数据，不请求服务端' };
  if (def.key === 'health') return { state: S.health?.ok ? 'ok' : S.healthErr ? 'fail' : 'unknown', note: S.healthErr || '' };
  if (def.key === 'model') return { state: S.modelInfo ? 'ok' : 'unknown', note: S.modelErr || '' };
  if (def.key === 'sessions') return { state: S.sessions.at ? 'ok' : S.sessionsErr ? 'fail' : 'unknown', note: S.sessionsErr || '' };
  if (def.key === 'view') return { state: S.ws.state === 'open' ? 'ok' : S.ws.degraded ? 'pending' : 'unknown', note: S.ws.degraded ? '/ws/view 未接入' : '' };
  return { state: 'unknown' };
}

function renderSelfCheck() {
  const body = $('#selfcheckBody');
  if (!body) return;
  body.innerHTML = SELFCHECK_DEFS.map((d) => {
    const row = selfcheckState(d);
    const ms = isNum(row.ms) ? `${row.ms} ms` : DASH;
    return `<tr>
      <td><span class="mono">${esc(d.path)}</span></td>
      <td><span class="badge badge-neutral">${esc(d.method)}</span></td>
      <td>${contractBadge(d.contract).outerHTML}</td>
      <td>${probeBadge(row.state, row.note).outerHTML}</td>
      <td class="cell-num">${esc(ms)}</td>
      <td class="cell-desc">${esc(d.desc)}${row.note && row.state !== 'ok' && row.state !== 'locked' ? `<br><span style="color:var(--muted)">${esc(row.note)}</span>` : ''}</td>
    </tr>`;
  }).join('');
  const meta = $('#selfcheckMeta');
  if (meta) setText(meta, S.selfcheck.at ? `上次自检 ${fmtHm(S.selfcheck.at)}` : (cfg.demo ? '演示数据' : '启动时探测'));
}

async function runSelfCheck() {
  if (S.selfcheck.running) return;
  if (cfg.demo) {
    const at = Date.now();
    S.selfcheck.rows = {
      health: { state: 'demo', ms: 1, note: '本地模拟' },
      model: { state: 'demo', ms: 1, note: '本地模拟' },
      sessions: { state: 'demo', ms: 2, note: '本地模拟' },
      session: { state: 'demo', note: '本地模拟' },
      view: { state: 'demo', note: '本地模拟 /ws/view' },
      capture: { state: 'locked', note: '采集端专用' },
    };
    S.selfcheck.at = at;
    renderSelfCheck();
    toast('当前是演示模式，自检结果为本机模拟', 'warn');
    return;
  }
  S.selfcheck.running = true;
  const btn = $('#btnSelfCheck');
  if (btn) { btn.disabled = true; btn.querySelector('span').textContent = '自检中…'; }
  const rows = {};
  try {
    for (const def of SELFCHECK_DEFS) {
      if (def.contract === 'locked') { rows[def.key] = { state: 'locked', note: '采集端专用' }; continue; }
      if (def.key === 'session') {
        if (!S.selectedSid) { rows[def.key] = { state: 'skip', note: '未选择 sid' }; continue; }
        if (findSummary(S.selectedSid) && isRecentSid(S.selectedSid)) {
          rows[def.key] = { state: 'skip', note: '历史会话不重复探测' };
          continue;
        }
        try {
          const { data, ms } = await getJSON(`/api/sessions/${encodeURIComponent(S.selectedSid)}`, 3500);
          rows[def.key] = { state: 'ok', ms, note: data ? '返回 JSON' : '空响应' };
        } catch (err) {
          rows[def.key] = {
            state: err.status === 404 ? 'pending' : 'fail',
            note: err.status === 404 ? 'HTTP 404 · 契约待实现' : err.message,
          };
        }
        continue;
      }
      if (def.key === 'view') {
        rows[def.key] = {
          state: S.ws.state === 'open' ? 'ok' : S.ws.degraded ? 'pending' : 'unknown',
          note: S.ws.state === 'open' ? 'WebSocket 已连接' : S.ws.degraded ? '/ws/view 未接入（前端已退化轮询）' : '尚未连接',
        };
        continue;
      }
      try {
        const { ms } = await getJSON(def.path, 4500);
        rows[def.key] = { state: 'ok', ms };
      } catch (err) {
        rows[def.key] = { state: 'fail', note: err.message };
      }
    }
    S.selfcheck.rows = rows;
    S.selfcheck.at = Date.now();
    renderSelfCheck();
    renderSystem();
    toast('接口自检完成', 'ok', 2400);
  } finally {
    S.selfcheck.running = false;
    if (btn) { btn.disabled = false; const s = btn.querySelector('span'); if (s) s.textContent = '运行接口自检'; }
  }
}

/* ---------- 连接设置 ---------- */
function fillSettings() {
  const set = (id, v) => { const n = $(id); if (n) n.value = v ?? ''; };
  set('#cfgBase', cfg.base);
  set('#cfgToken', cfg.token);
  set('#cfgSid', cfg.sid);
  set('#cfgPoll', String(cfg.pollMs || 2000));
  set('#cfgLxBase', cfg.livenessBase);
  set('#cfgLxKey', lxKey);
  set('#cfgLxFrames', cfg.framesFormat || 'dataurl');
  const ws = $('#cfgWs'); if (ws) ws.checked = !!cfg.ws;
  const demo = $('#cfgDemo'); if (demo) demo.checked = !!cfg.demo;
  const mock = $('#cfgLxMock'); if (mock) mock.checked = !!cfg.lxMock;
  const test = $('#settingsTest'); if (test) test.hidden = true;
}

function openSettings() {
  fillSettings();
  openDrawer('#settingsDrawer');
}

function readSettings() {
  const val = (id) => ($(id)?.value || '').trim();
  const base = val('#cfgBase');
  if (base) {
    try {
      const u = new URL(base);
      if (!/^https?:$/.test(u.protocol)) throw new Error('协议');
    } catch {
      return { error: 'API 基址必须是 http:// 或 https:// 开头的完整地址。' };
    }
  }
  const lxBase = val('#cfgLxBase');
  if (lxBase) {
    try {
      const u = new URL(lxBase);
      if (!/^https?:$/.test(u.protocol)) throw new Error('协议');
    } catch {
      return { error: '活体服务基址必须是 http:// 或 https:// 开头的完整地址。' };
    }
  }
  return {
    base: base.replace(/\/+$/, ''),
    token: val('#cfgToken'),
    sid: val('#cfgSid'),
    pollMs: Number($('#cfgPoll')?.value || 2000),
    ws: !!$('#cfgWs')?.checked,
    demo: !!$('#cfgDemo')?.checked,
    livenessBase: lxBase.replace(/\/+$/, ''),
    framesFormat: $('#cfgLxFrames')?.value || 'dataurl',
    lxMock: !!$('#cfgLxMock')?.checked,
    lxKey: $('#cfgLxKey')?.value || '',
  };
}

async function testSettings() {
  const read = readSettings();
  const box = $('#settingsTest');
  if (!box) return;
  box.hidden = false;
  if (read.error) {
    box.dataset.ok = 'false';
    box.textContent = read.error;
    return;
  }
  box.dataset.ok = '';
  box.textContent = '正在探测 /healthz …';
  const base = read.base || (location.protocol === 'file:' ? 'http://127.0.0.1:8000' : location.origin);
  const started = performance.now();
  try {
    const res = await probeUrl(`${base}/healthz`, 3500);
    const ms = Math.round(performance.now() - started);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    box.dataset.ok = 'true';
    box.innerHTML = `连接成功 · <b>${ms} ms</b> · version=${esc(data.version || '?')} · sessions=${esc(data.sessions ?? '?')} · face_backend=${esc(data.face_backend || '?')}`;
    try {
      const r2 = await probeUrl(`${base}/api/sessions`, 3500);
      if (r2.ok) {
        const d2 = await r2.json();
        box.innerHTML += `<br>会话：live=${(d2.live || []).length} · recent=${(d2.recent || []).length}`;
      }
    } catch { /* ignore */ }
  } catch (err) {
    box.dataset.ok = 'false';
    box.textContent = `连接失败：${err.message}。请确认服务已启动；跨源请用 serve.py 同源访问。`;
  }
}

async function saveSettings() {
  const read = readSettings();
  const box = $('#settingsTest');
  if (read.error) {
    if (box) { box.hidden = false; box.dataset.ok = 'false'; box.textContent = read.error; }
    return;
  }
  cfg = {
    base: read.base,
    token: read.token,
    sid: read.sid,
    pollMs: read.pollMs,
    ws: read.ws,
    demo: read.demo,
    livenessBase: read.livenessBase,
    framesFormat: read.framesFormat,
    lxMock: read.lxMock,
  };
  lxKey = read.lxKey;
  saveCfg();
  syncLivenessUi();
  syncDemoToggles();
  closeDrawer($('#settingsDrawer'));
  toast('设置已保存，正在重新连接…', 'info', 2600);
  await restartApp();
}

function resetSettings() {
  const backup = cfg;
  const backupKey = lxKey;
  cfg = Object.assign({}, DEFAULT_CFG);
  lxKey = '';
  fillSettings();
  cfg = backup;
  lxKey = backupKey;
  toast('已填入默认值，点击「保存并重连」后生效', 'info');
}

async function restartApp() {
  closeWS(true);
  stopPolling();
  stopDemo();
  S.frames.clear();
  S.frameGen.clear();
  S.series.clear();
  S.prevState.clear();
  S.lastRound.clear();
  S.lastRecheck.clear();
  S.selectedSid = null;
  S.serverDemo = false;
  S.health = null;
  S.modelInfo = null;
  S.healthErr = null;
  S.healthFails = 0;
  S.modelErr = null;
  S.sessions = { live: [], recent: [], at: 0 };
  S.sessionsErr = null;
  S.selfcheck.rows = {};
  S.selfcheck.at = 0;
  S.bannersSig = '';
  S.events = [];
  S.ws.state = 'idle';
  S.ws.degraded = false;
  S.ws.authError = false;
  S.ws.attempts = 0;
  S.ws.generation += 1;
  updateWatermark();
  renderStatus();
  renderBanners();
  renderSessions();
  renderLive();
  renderChart();
  renderMetrics();
  renderHistory();
  renderSystem();

  if (cfg.demo) {
    startDemo();
    return;
  }
  await resolveBase();
  await refreshHealth();
  await refreshSessions();
  await refreshModelInfo(true);
  startPolling();
  if (cfg.ws) connectWS();
  renderAll();
}

function renderAll() {
  renderStatus();
  renderBanners();
  renderSessions();
  renderLive();
  renderChart();
  renderMetrics();
  renderHistory();
  renderSystem();
  renderFrameError();
  updateWatermark();
}

function syncDemoToggles() {
  const a = $('#demoToggle');
  const b = $('#cfgDemo');
  if (a) a.checked = !!cfg.demo;
  if (b) b.checked = !!cfg.demo;
}

function updateWatermark() {
  const wm = $('#demoWatermark');
  if (!wm) return;
  wm.hidden = !demoActive();
}

async function setDemo(on) {
  const next = !!on;
  if (cfg.demo === next && S.demo.on === next) { syncDemoToggles(); return; }
  cfg.demo = next;
  saveCfg();
  syncDemoToggles();
  if (next) {
    stopPolling();
    closeWS(true);
    startDemo();
    toast('已开启本地演示数据（非服务端结论）', 'info');
  } else {
    stopDemo();
    S.frames.clear();
  S.frameGen.clear();
    S.series.clear();
    S.prevState.clear();
    S.lastRound.clear();
  S.lastRecheck.clear();
    S.selectedSid = null;
    S.serverDemo = false;
    S.sessions = { live: [], recent: [], at: 0 };
    S.health = null;
    S.modelInfo = null;
    S.healthErr = null;
    S.healthFails = 0;
    S.modelErr = null;
    S.bannersSig = '';
    updateWatermark();
    renderAll();
    toast('已退出演示，正在连接真实服务…', 'info');
    await restartApp();
  }
}

/* ---------- 活体核验 ---------- */
const LX_ACTIONS = {
  mouth: { name: '张嘴', en: 'mouth', hint: '请把嘴张大，保持约 1.5 秒' },
  // 转头提示与上游方向语义相反：上游 turn_right 指"鼻尖偏向画面右侧"，
  // 对自拍镜头就是用户向自己的左侧转。后端已做双向复判，这里给更大幅度的提示。
  turn_left: { name: '向右转头', en: 'turn_left', hint: '请向你的右侧转头，转到能看见一侧耳朵（约 30°），保持约 1.5 秒' },
  turn_right: { name: '向左转头', en: 'turn_right', hint: '请向你的左侧转头，转到能看见一侧耳朵（约 30°），保持约 1.5 秒' },
  blink: { name: '眨眼', en: 'blink', hint: '请自然眨眼 2~3 次' },
};

function lxActionName(a, serverName) {
  return serverName || LX_ACTIONS[a]?.name || a;
}

function lxAvailable() {
  // 后端 /healthz 的 liveness_available；旧版没有这个字段时返回 null（未知）
  if (!S.health) return null;
  return typeof S.health.liveness_available === 'boolean' ? S.health.liveness_available : null;
}

function syncLivenessUi() {
  const mock = !!cfg.lxMock;
  const avail = lxAvailable();
  const badge = $('#lxModeBadge');
  if (badge) {
    if (mock) {
      badge.className = 'badge badge-warning';
      setText(badge, '演示模式 · 不判定');
      badge.title = '只演示流程，不请求活体服务，也不会给出「通过」';
    } else if (avail === false) {
      badge.className = 'badge badge-danger';
      setText(badge, '活体未接入');
      badge.title = '后端 liveness_available=false：没有可用的活体服务，核验会拒绝执行';
    } else {
      badge.className = 'badge badge-info';
      setText(badge, '真实接口');
      badge.title = '走后端 /api/liveness/*：挑战状态与上游密钥都在服务端，页面拿不到 key';
    }
  }
  setText($('#lxBaseLabel'), `${cfg.livenessBase || '同源后端 /api/liveness'}${lxKey ? ' · 已带 Key' : ''}`);
  const tools = $('#lxMockTools');
  if (tools) tools.hidden = !mock;
  const offline = $('#lxOfflineNote');
  if (offline) {
    const show = mock || avail === false;
    offline.hidden = !show;
    setText($('#lxOfflineText'), mock
      ? '演示模式：只走界面流程，不提交画面、不产生核验结论（不会出现「通过」）。'
      : '活体服务未接入（后端 liveness_available=false）：本面板不会给出「通过」。需要真实核验时，先启动 20090 活体服务并开启后端 liveness。');
  }
  const start = $('#btnLxStart');
  if (start && !S.lx.running) {
    const blocked = !mock && avail === false;
    start.disabled = blocked;
    start.title = blocked
      ? '活体服务未接入（20090 未启动）：无法核验，也不会给「通过」'
      : '';
  }
  lxSyncPanel();
}

/* ---------- 触发链：实时监测 → 疑似 AI 合成 → 活体核验 ---------- */
const LX_COOLDOWN_MS = 90000;

function lxPhaseState() {
  const lx = S.lx;
  if (!lx.armed) return 'standby';
  if (lx.phase === 'running') return 'running';
  if (lx.phase === 'passed') return 'passed';
  if (lx.phase === 'failed') return 'failed';
  return 'armed';
}

function lxUpdateStandbyMeta() {
  const meta = $('#lxStandbyMeta');
  if (!meta || S.lx.armed) return;
  const sid = S.selectedSid;
  const frame = sid ? S.frames.get(sid) : null;
  const fused = frame?.fused;
  if (!fused) {
    meta.textContent = '最近判定 ——';
    return;
  }
  meta.textContent = `最近判定 ${stateLabel(fused.state)} · ema ${fmt(fused.ema)}`;
}

function lxSyncPanel() {
  const panel = $('#lxPanel');
  if (!panel) return;
  const lx = S.lx;
  const armed = !!lx.armed;
  const state = lxPhaseState();
  panel.dataset.state = state;

  const standby = $('#lxStandby');
  if (standby) standby.hidden = armed;
  const bar = $('#lxTriggerBar');
  if (bar) bar.hidden = !armed;
  const body = $('#lxBody');
  if (body) body.hidden = !armed;

  const judge = $('#lxChainJudge');
  if (judge) judge.classList.toggle('is-hit', armed);
  const verify = $('#lxChainVerify');
  if (verify) {
    verify.classList.toggle('is-active', state === 'running');
    verify.classList.toggle('is-done', state === 'passed');
    verify.classList.toggle('is-error', state === 'failed');
    verify.classList.toggle('is-live', state === 'armed');
  }

  const chainText = $('#lxChainText');
  if (chainText) {
    const labels = {
      standby: '未满足触发条件',
      armed: lx.phase === 'warn' ? '引导重做' : '已触发 · 等待开始',
      running: '核验进行中',
      passed: '核验通过',
      failed: '核验未通过',
    };
    chainText.textContent = labels[state] || labels.standby;
  }

  const badge = $('#lxStatusBadge');
  if (badge) {
    if (!armed && lx.phase === 'idle') {
      badge.className = 'badge badge-neutral';
      badge.textContent = '待触发';
    } else if (armed && lx.phase === 'idle' && badge.classList.contains('badge-neutral')) {
      badge.className = 'badge badge-warning';
      badge.textContent = '已触发 · 待开始';
    }
  }
  // 真实路径下活体服务没接上时，按钮保持禁用（lxReset 会把它复位成可用）
  const startBtn = $('#btnLxStart');
  if (startBtn && !lx.running && !cfg.lxMock && lxAvailable() === false) {
    startBtn.disabled = true;
  }
  lxUpdateStandbyMeta();
}

/* 高风险管理自动触发时，如果实时预览已经开着「本机摄像头」，直接借用它做活体，
   用户不用再去点一次「启用摄像头」。屏幕共享不能借（拍不到本人脸）。 */
function lxAdoptLiveCamera() {
  if (S.lx.stream) return true;
  if (S.stream.src !== 'camera' || !S.stream.stream) return false;
  try {
    const clone = S.stream.stream.clone();
    S.lx.stream = clone;
    const video = $('#lxVideo');
    if (video) { video.srcObject = clone; video.hidden = false; }
    const ph = $('#lxPlaceholder'); if (ph) ph.hidden = true;
    const btn = $('#btnLxCamera');
    if (btn) { const s = btn.querySelector('span'); if (s) s.textContent = '关闭摄像头'; }
    return true;
  } catch {
    return false;
  }
}

function lxWaitVideo(timeoutMs = 1800) {
  const video = $('#lxVideo');
  if (video && video.videoWidth) return Promise.resolve(true);
  return new Promise((resolve) => {
    const t0 = performance.now();
    const tick = () => {
      if (video && video.videoWidth) return resolve(true);
      if (performance.now() - t0 >= timeoutMs) return resolve(false);
      setTimeout(tick, 120);
    };
    tick();
  });
}

function lxArm(sid, frame, mode = 'auto', force = false) {
  const lx = S.lx;
  if (lx.running) {
    if (mode !== 'auto') toast('活体核验正在进行中', 'info', 2400);
    return false;
  }
  const now = Date.now();
  if (!force) {
    if (lx.armed) return false;
    if (now - (lx.lastTriggerAt || 0) < LX_COOLDOWN_MS) return false;
  }
  const fused = frame?.fused || null;
  const realSid = sid || S.selectedSid || '';
  lx.armed = true;
  lx.phase = 'idle';
  lx.result = null;
  lx.lastTriggerAt = now;
  lx.trigger = {
    sid: realSid || '—',
    at: now,
    ema: fused && isNum(fused.ema) ? Number(fused.ema) : null,
    state: fused?.state || 'manual',
    level: fused?.level || '',
    mode,
  };

  const autoTitle = fused?.state === 'gated'
    ? '已触发：实时监测判定疑似 AI 合成'
    : '已触发：实时监测判定为高风险';
  setText($('#lxTriggerTitle'), mode === 'manual' ? '已手动触发活体核验（联调用）' : autoTitle);
  setText($('#lxTriggerMeta'), [
    `会话 ${sidShort(lx.trigger.sid, 24)}`,
    `fused.state=${lx.trigger.state}`,
    `ema ${lx.trigger.ema === null ? DASH : fmt(lx.trigger.ema)}`,
    fmtHm(now),
  ].join(' · '));

  const badge = $('#lxStatusBadge');
  if (badge) {
    badge.className = 'badge badge-warning';
    badge.textContent = mode === 'manual' ? '手动触发' : '疑似 · 已触发';
  }

  lxSyncPanel();
  pushEvent(mode === 'manual' ? 'warn' : 'alert', `活体核验${mode === 'manual' ? '手动' : '自动'}触发 · 会话 <b>${esc(sidShort(lx.trigger.sid))}</b>`);
  if (mode !== 'manual') toast('实时监测判定疑似 AI 合成，已触发活体核验', 'danger', 6000);

  const panel = $('#lxPanel');
  if (panel) {
    const rect = panel.getBoundingClientRect();
    if (rect.top > window.innerHeight - 90 || rect.bottom < 80) {
      window.setTimeout(() => {
        if (S.route === 'live') panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }, 140);
    }
  }

  // 摄像头已经在采集：视为本人已授权，直接进入动作核验。
  // 自动触发（高风险/疑似）时先尝试借用实时预览的摄像头，借不到再提示用户开。
  if (mode !== 'manual') lxAdoptLiveCamera();
  if (lx.stream && S.route === 'live') {
    window.setTimeout(async () => {
      if (!S.lx.armed || S.lx.running) return;
      await lxWaitVideo(1500);
      if (S.lx.armed && !S.lx.running) lxStart();
    }, 320);
  } else if (mode !== 'manual') {
    toast('实时监测已判定高风险，活体核验已就绪：请点「启用摄像头」完成动作核验', 'warn', 7000);
  }
  return true;
}

function lxDisarm() {
  const lx = S.lx;
  if (lx.running) lxReset();
  lx.armed = false;
  lx.phase = 'idle';
  lx.trigger = null;
  lx.result = null;
  lxReset(true);
  lxStopCamera();
  lxSetStatus('idle', '待触发');
}

function lxMaybeTrigger(sid, frame) {
  const fused = frame?.fused;
  if (!fused) return;
  // 联动条件：进入高危（level=high，含 watching/静态判非实时）或已经 gated。
  // 原来只认 state==='gated'，于是"高风险迹象"（level=high 但还没累计到 gated）
  // 永远不触发活体核验 —— 2026-12-04 用户实测的联动缺口。
  const hot = fused.state === 'gated' || fused.level === 'high';
  if (!hot) return;
  if (S.lx.running || S.lx.armed) return;
  if (Date.now() - (S.lx.lastTriggerAt || 0) < LX_COOLDOWN_MS) return;
  lxArm(sid, frame, 'auto');
}

function lxSetStep(key, state, label) {
  const map = { health: 'lxStepHealth', challenge: 'lxStepChallenge', actions: 'lxStepActions', final: 'lxStepFinal' };
  const li = $(`#${map[key]}`);
  if (!li) return;
  li.classList.remove('is-active', 'is-done', 'is-error');
  if (state) li.classList.add(`is-${state}`);
  const st = li.querySelector('.lx-step-state');
  if (st) st.textContent = label || (state === 'active' ? '进行中' : state === 'done' ? '完成' : state === 'error' ? '需重做' : '待开始');
}

function lxSetStatus(kind, label) {
  const map = { idle: 'badge-neutral', running: 'badge-info', ok: 'badge-safe', warn: 'badge-warning', error: 'badge-danger' };
  const b = $('#lxStatusBadge');
  if (b) {
    b.className = `badge ${map[kind] || map.idle}`;
    setText(b, label);
  }
  const flow = $('#lxFlowBadge');
  if (flow) {
    flow.className = `badge ${map[kind] || map.idle}`;
    setText(flow, label === '待触发' ? '未开始' : label);
  }
  S.lx.phase = { idle: 'idle', running: 'running', ok: 'passed', warn: 'warn', error: 'failed' }[kind] || 'idle';
  lxSyncPanel();
}

function lxSetHint(text) {
  const h = $('#lxActionHint');
  if (!h) return;
  h.textContent = text || '';
  h.classList.toggle('is-on', !!text);
}

function lxSetRec(on, text) {
  const rec = $('#lxRec');
  const recText = $('#lxRecText');
  const oval = $('#lxOval');
  if (rec) rec.classList.toggle('is-rec', on);
  setText(recText, text || (on ? '录制中' : '待机'));
  if (oval) oval.classList.toggle('is-rec', on);
}

function lxTimerStart() {
  lxTimerStop();
  S.lx.startedAt = Date.now();
  const tick = () => {
    const s = Math.floor((Date.now() - S.lx.startedAt) / 1000);
    const mm = String(Math.floor(s / 60)).padStart(2, '0');
    const ss = String(s % 60).padStart(2, '0');
    setText($('#lxTimer'), `${mm}:${ss}`);
  };
  tick();
  S.lx.timer = setInterval(tick, 1000);
}

function lxTimerStop() {
  if (S.lx.timer) clearInterval(S.lx.timer);
  S.lx.timer = null;
}

function lxResetActions() {
  const box = $('#lxActions');
  if (!box) return;
  box.innerHTML = S.lx.actions.map((a, i) => `<li data-idx="${i}" data-action="${esc(a)}">
    <span class="lx-a-idx">${i + 1}</span>
    <strong>${esc(lxActionName(a, S.lx.actionNames?.[i]))}</strong><small>${esc(a)}</small>
    <span class="lx-a-state">待开始</span>
  </li>`).join('');
}

function lxActionState(i, state, text) {
  const li = $(`#lxActions li[data-idx="${i}"]`);
  if (!li) return;
  li.classList.remove('is-active', 'is-done', 'is-error');
  if (state) li.classList.add(`is-${state}`);
  const st = li.querySelector('.lx-a-state');
  if (st) st.textContent = text || '';
}

function lxReset(keepStatus = false) {
  const lx = S.lx;
  if (lx.cancel) lx.cancel.cancelled = true;
  if (lx.retryResolve) {
    const r = lx.retryResolve;
    lx.retryResolve = null;
    r('cancel');
  }
  lx.running = false;
  lx.phase = 'idle';
  lx.result = null;
  lx.challenge = null;
  lx.actions = [];
  lx.actionNames = [];
  lx.idx = 0;
  lx.results = [];
  lx.lastSegment = null;
  lx.guidance = null;
  lx.mockFail = false;
  lx.mockGuidance = false;
  lxTimerStop();
  setText($('#lxTimer'), '00:00');
  lxSetRec(false, '待机');
  lxSetHint('');
  for (const k of ['health', 'challenge', 'actions', 'final']) lxSetStep(k, null, '待开始');
  const challenge = $('#lxChallenge');
  if (challenge) challenge.hidden = true;
  const guidance = $('#lxGuidance');
  if (guidance) guidance.hidden = true;
  const result = $('#lxResult');
  if (result) result.hidden = true;
  const actions = $('#lxActions');
  if (actions) actions.innerHTML = '';
  const start = $('#btnLxStart');
  if (start) { start.disabled = false; const s = start.querySelector('span'); if (s) s.textContent = '开始核验'; }
  if (!keepStatus) lxSetStatus('idle', '未开始');
}

function showLxGuidance(text, code = 2103) {
  const box = $('#lxGuidance');
  if (!box) return;
  box.hidden = false;
  setText($('#lxGuidanceText'), text || '未检测到动作，请按提示重做本段。');
  setText($('#lxCodeBadge'), String(code));
  lxSetStatus('warn', '引导重做');
}

function hideLxGuidance() {
  const box = $('#lxGuidance');
  if (box) box.hidden = true;
}

async function lxRequest(path, body, timeout = 30000, method = 'POST') {
  // 默认同源后端（/api/liveness/*）：挑战状态与上游密钥都在服务端，
  // 页面拿不到 key，也不能自己伪造 challenge_id。
  // 注意 effectiveBase() 在同源探测成功时会返回空串（REST 侧表示"相对路径"），
  // 这里必须补成 location.origin，否则 fetch('') 会直接报 Failed to fetch。
  const raw = cfg.livenessBase || effectiveBase() || '';
  const base = (raw || (location.protocol === 'file:' ? 'http://127.0.0.1:8000' : location.origin))
    .replace(/\/+$/, '');
  if (!base) throw new Error('未配置后端地址');
  let sameOrigin = !cfg.livenessBase;
  try { sameOrigin = new URL(base).origin === location.origin; } catch { sameOrigin = false; }
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  // 同源走本服务的 X-API-Key（cfg.token）；独立活体服务才用它的 lxKey
  if (sameOrigin) headers['X-API-Key'] = cfg.token || '';
  else if (lxKey) headers['X-API-Key'] = lxKey;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const res = await fetch(`${base}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: ctrl.signal,
    });
    const text = await res.text();
    let json = null;
    try { json = text ? JSON.parse(text) : null; } catch { json = { _raw: text }; }
    if (!res.ok) {
      const msg = json?.message || json?.detail || text.slice(0, 120);
      throw new Error(`HTTP ${res.status}${msg ? ` · ${msg}` : ''}`);
    }
    return json;
  } catch (err) {
    if (err.name === 'AbortError') throw new Error('请求超时（活体判定在 CPU 上可能需 5–8 秒）');
    // 浏览器只在网络层失败时抛 TypeError: Failed to fetch，最常见就是基址写错/服务没起。
    // 这里把实际请求的基址带出来，别再让用户对着一句 Failed to fetch 猜。
    if (err instanceof TypeError) {
      throw new Error(`连不上活体服务 ${base}（网络错误或跨域被拦）。请到「接口设置」把「活体服务基址」留空，改用同源后端 /api/liveness/*`);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function lxPayload(json) {
  if (json && typeof json === 'object') {
    if (json.data && typeof json.data === 'object') return json.data;
    return json;
  }
  return {};
}

function lxPickChallenge(json) {
  const data = lxPayload(json);
  const raw = Array.isArray(data.actions) ? data.actions.slice() : [];
  const names = Array.isArray(data.action_names) ? data.action_names.slice() : [];
  const allowed = ['mouth', 'turn_left', 'turn_right', 'blink'];
  const actions = [];
  const actionNames = [];
  raw.forEach((a, i) => {
    if (allowed.includes(a)) {
      actions.push(a);
      actionNames.push(names[i] || lxActionName(a));
    }
  });
  if (!actions.length) throw new Error('挑战里没有可用动作（期望 mouth / turn_left / turn_right / blink）');
  const flash = Array.isArray(data.flash_pattern) ? data.flash_pattern : [];
  return {
    id: data.challenge_id || data.challengeId || data.id || '—',
    actions: actions.slice(0, 3),
    actionNames: actionNames.slice(0, 3),
    flash,
  };
}

function lxMockChallenge() {
  const actions = ['mouth', 'turn_left', 'turn_right'];
  for (let i = actions.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [actions[i], actions[j]] = [actions[j], actions[i]];
  }
  return {
    id: `mock-${Math.random().toString(16).slice(2, 8)}`,
    actions,
    actionNames: actions.map((a) => lxActionName(a)),
    flash: [],
  };
}

let _lxCanvas = null;
let _lxCtx = null;

function lxGrabFrame() {
  const video = $('#lxVideo');
  if (!S.lx.stream || !video || !video.videoWidth) throw new Error('请先启用摄像头');
  // 960 宽（摄像头原生）：SfM 的残差是像素量级的，480/640 下 3D 证据会被
  // 压缩/缩放抹平成"平面证据"，真人在最后一步被判 3D 不一致。
  const w = 960;
  const h = Math.max(1, Math.round((w * video.videoHeight) / video.videoWidth));
  if (!_lxCanvas) {
    _lxCanvas = document.createElement('canvas');
    _lxCtx = _lxCanvas.getContext('2d');
  }
  if (_lxCanvas.width !== w || _lxCanvas.height !== h) {
    _lxCanvas.width = w;
    _lxCanvas.height = h;
  }
  _lxCtx.drawImage(video, 0, 0, w, h);
  const data = _lxCanvas.toDataURL('image/jpeg', 0.85);
  return cfg.framesFormat === 'base64' ? data.split(',')[1] : data;
}

async function lxCaptureFrames(durationMs = 1500, gap = 160) {
  if (!S.lx.stream) throw new Error('请先启用摄像头');
  const frames = [];
  const end = performance.now() + durationMs;
  while (performance.now() < end) {
    frames.push(lxGrabFrame());
    await sleep(gap);
  }
  return frames;
}

const LX_FLASH_COLORS = { red: '#ff0000', green: '#00ff00', blue: '#0000ff' };

/* 炫瞳闪光段：先 0.6s 全黑基线（上游按"暗底基线"测色彩响应），
   再按服务端下发的顺序整屏纯红/绿/蓝各 0.6s；摄像头拍人脸反光。
   全屏 + 纯色是为了让真实屏幕光在脸上产生足够强的通道差异。 */
async function lxFlashPhase(pattern) {
  const overlay = $('#lxFlashOverlay');
  const frames = [];
  const grabFor = async (ms, color) => {
    if (overlay) {
      overlay.hidden = !color;
      overlay.style.background = color || '';
    }
    const end = performance.now() + ms;
    while (performance.now() < end) {
      frames.push(lxGrabFrame());
      await sleep(45);
    }
  };
  try {
    // 0.9s 全黑基线（上游按整段前 28% 当暗底基线；0.9/3.3≈27%）
    await grabFor(900, '#000000');
    for (const c of pattern) {
      await grabFor(800, LX_FLASH_COLORS[c] || '#ffffff');
    }
  } finally {
    if (overlay) { overlay.hidden = true; overlay.style.background = ''; }
  }
  return frames;
}

function lxWaitRetry() {
  return new Promise((resolve) => {
    S.lx.retryResolve = resolve;
  });
}

function lxParseSegment(json) {
  const data = lxPayload(json);
  // 已结算（passed 是布尔）→ 这是最终结论，不是"本段没做到"
  if (typeof data.passed === 'boolean') return { guidance: false, payload: data };
  const code = Number(json?.code ?? data.code ?? 0);
  if (code === 2103 || Number(data.code) === 2103) {
    return {
      guidance: true,
      code: 2103,
      text: data.guidance || data.message || data.hint || data.reason || json?.msg || '未检测到动作，请按提示重做本段。',
    };
  }
  if (data.passed === false && (data.guidance || data.message)) {
    return { guidance: true, code, text: data.guidance || data.message };
  }
  if (code !== 0 && code !== 200 && code !== undefined) {
    return { guidance: false, error: `code=${code} · ${data.message || '服务端返回失败'}`, payload: data };
  }
  return { guidance: false, payload: data };
}

async function lxRunAction(index, token) {
  const action = S.lx.actions[index];
  const name = lxActionName(action, S.lx.actionNames?.[index]);
  lxActionState(index, 'active', '录制中');
  lxSetHint(LX_ACTIONS[action]?.hint || `请完成「${name}」`);
  lxSetRec(true, '录制中');
  const startedAt = performance.now();
  let attempt = 0;

  while (true) {
    if (token.cancelled) throw new Error('已取消');
    let result;
    if (cfg.lxMock) {
      await sleep(1250);
      if (S.lx.mockGuidance) {
        S.lx.mockGuidance = false;
        result = { guidance: true, code: 2103, text: `未检测到「${name}」动作，请正对镜头重做本段。` };
      } else {
        // 演示不产生"通过"：只演示流程，结论一律为空
        result = { guidance: false, payload: { index, action, demo: true, passed: null, score: null } };
      }
    } else {
      await sleep(300);
      // 上游用"段内前 16 帧"当基线：先拍 ~1.6s 正脸，再提示动作、拍 ~2.4s。
      // 之前只拍 1.5s/10 帧，基线把动作也吃进去，真人反而被判"没做动作"。
      lxSetHint(`准备：正对镜头，先别动（「${name}」马上开始）`);
      const baseFrames = await lxCaptureFrames(1600, 80);
      lxSetHint(`现在开始：${LX_ACTIONS[action]?.hint || `请完成「${name}」`}`);
      const actFrames = await lxCaptureFrames(2600, 80);
      const frames = baseFrames.concat(actFrames);
      S.lx.framesSent += frames.length;
      const json = await lxRequest('/api/liveness/segment', {
        challenge_id: S.lx.challenge.id,
        index,
        action,
        frames,
      }, 45000);
      S.lx.lastSegment = lxPayload(json);
      result = lxParseSegment(json);
    }

    if (result.guidance) {
      lxActionState(index, 'error', '需重做');
      lxSetRec(false, '暂停');
      showLxGuidance(result.text, result.code || 2103);
      lxSetHint('');
      const decision = await lxWaitRetry();
      hideLxGuidance();
      if (decision !== 'retry' || token.cancelled) throw new Error('已取消重做');
      attempt += 1;
      if (attempt > 4) throw new Error('同一动作重做次数过多');
      lxActionState(index, 'active', '重录中');
      lxSetRec(true, '录制中');
      lxSetStatus('running', '进行中');
      continue;
    }
    if (result.error) throw new Error(result.error);
    S.lx.results.push(result.payload);
    break;
  }
  lxActionState(index, 'done', cfg.lxMock ? '演示' : '通过');
  lxSetRec(false, '待机');
  lxSetHint('');
  const used = ((performance.now() - startedAt) / 1000).toFixed(1);
  return used;
}

function lxRenderResult(json) {
  const data = lxPayload(json);
  const demo = data.demo === true || data.backend === 'mock-realhuman' || !!cfg.lxMock;
  const claimed = data.passed === true || data.result === 'pass' || data.liveness === true;
  const hasFrames = Number(S.lx.framesSent || 0) > 0;
  // 唯一允许「通过」的条件：不是演示、服务端明确 passed、且真的提交过画面帧。
  // 摄像头没开时 framesSent=0，哪怕后端/页面声称 passed 也一律按未核验处理。
  const passed = !demo && claimed && hasFrames;
  const blocked = claimed && !demo && !hasFrames;
  S.lx.result = { passed, demo, at: Date.now() };
  const box = $('#lxResult');
  if (!box) return;
  box.hidden = false;
  box.dataset.passed = passed ? 'true' : 'false';
  const icon = $('#lxResultIcon');
  if (icon) icon.innerHTML = `<svg class="ico"><use href="#${passed ? 'i-check' : demo || blocked ? 'i-info' : 'i-alert'}"/></svg>`;
  const title = demo ? '演示数据 · 未核验'
    : passed ? '活体核验通过'
      : blocked ? '未核验（没有提交真实画面）'
        : '活体核验未通过';
  setText($('#lxResultTitle'), title);
  setText($('#lxResultSub'), demo
    ? 'demo=true · 演示模式不产生核验结论'
    : `passed=${passed}${data.code !== undefined ? ` · code=${data.code}` : ''}${hasFrames ? '' : ' · frames_sent=0'}`);
  const rb = $('#lxResultBadge');
  if (rb) {
    rb.className = `badge ${passed ? 'badge-safe' : demo || blocked ? 'badge-warning' : 'badge-danger'}`;
    setText(rb, passed ? '通过' : demo ? '演示' : blocked ? '未核验' : '未通过');
  }
  const kv = $('#lxResultKv');
  if (kv) {
    const skip = new Set(['passed', 'checks', 'frames']);
    const entries = Object.entries(data).filter(([k, v]) => !skip.has(k) && (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean')).slice(0, 8);
    kv.innerHTML = entries.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('') || `<div><dt>结果</dt><dd>${passed ? 'passed' : 'failed'}</dd></div>`;
  }
  lxSetStatus(passed ? 'ok' : demo || blocked ? 'warn' : 'error', passed ? '核验通过' : demo ? '演示 · 未核验' : blocked ? '未核验' : '未通过');
  toast(
    passed ? '活体核验通过' : demo ? '演示结束：本次没有真实核验结论' : blocked ? '没有采集到真实画面，不能给出核验结论' : '活体核验未通过，请按引导重试',
    passed ? 'ok' : demo || blocked ? 'warn' : 'danger',
  );
}

async function lxStart() {
  const lx = S.lx;
  if (lx.running) return;
  // 硬门槛：活体核验必须采集本人实时画面。摄像头没开一律不开始、不出结论。
  const video = $('#lxVideo');
  // 刚借用的摄像头可能还没出第一帧，等最多 1.5s 再判定
  if (lx.stream && (!video || !video.videoWidth)) await lxWaitVideo(1500);
  if (!lx.stream || !video || !video.videoWidth) {
    toast('活体核验必须启用摄像头：请先点「启用摄像头」，再开始核验', 'danger', 6000);
    const b = $('#lxStatusBadge');
    if (b) { b.className = 'badge badge-warning'; b.textContent = '未核验 · 需摄像头'; }
    return;
  }
  const avail = lxAvailable();
  if (!cfg.lxMock && avail === false) {
    toast('活体服务未接入（20090 未启动）：本机做不了真实核验，不会给出「通过」', 'danger', 7000);
    const b = $('#lxStatusBadge');
    if (b) { b.className = 'badge badge-danger'; b.textContent = '未接入'; }
    return;
  }
  lx.framesSent = 0;
  if (!lx.armed) {
    const sid = S.selectedSid || '';
    lxArm(sid, sid ? S.frames.get(sid) : null, 'manual', true);
  }
  lxReset();
  lx.running = true;
  const token = { cancelled: false };
  lx.cancel = token;
  const start = $('#btnLxStart');
  if (start) { start.disabled = true; const s = start.querySelector('span'); if (s) s.textContent = '核验中…'; }
  lxSetStatus('running', '进行中');
  lxTimerStart();

  try {
    // 1. 探活
    lxSetStep('health', 'active', '探测中');
    if (cfg.lxMock) {
      await sleep(420);
      lxSetStep('health', 'done', '模拟通过');
    } else {
      const healthPath = cfg.livenessBase ? '/api/health' : '/healthz';
      const health = await lxRequest(healthPath, undefined, 8000, 'GET');
      const hd = lxPayload(health);
      lxSetStep('health', 'done', hd.status || hd.version || 'ok');
    }
    if (token.cancelled) throw new Error('已取消');

    // 2. 挑战
    lxSetStep('challenge', 'active', '领取中');
    const json = cfg.lxMock ? null : await lxRequest('/api/liveness/challenge', {}, 12000);
    const challenge = cfg.lxMock ? lxMockChallenge() : lxPickChallenge(json);
    const actions = challenge.actions;
    if (!actions.length) throw new Error('挑战为空');
    if (actions.length < 3) toast(`挑战只返回 ${actions.length} 个动作（契约为 3 个），按实际动作继续`, 'warn');
    lx.challenge = challenge;
    lx.actions = actions;
    lx.actionNames = challenge.actionNames;
    setText($('#lxChallengeId'), challenge.id);
    const flashN = Array.isArray(challenge.flash) ? challenge.flash.length : 0;
    setText($('#lxChallengeMeta'), `${actions.length} 段${flashN ? ` · 炫瞳 ${flashN} 色` : ''}`);
    const chBox = $('#lxChallenge');
    if (chBox) chBox.hidden = false;
    lxResetActions();
    lxSetStep('challenge', 'done', `${actions.length} 段`);

    // 3. 动作段
    lxSetStep('actions', 'active', `0/${actions.length}`);
    for (let i = 0; i < actions.length; i += 1) {
      if (token.cancelled) throw new Error('已取消');
      lxSetStep('actions', 'active', `${i}/${actions.length}`);
      await lxRunAction(i, token);
      lxSetStep('actions', 'active', `${i + 1}/${actions.length}`);
    }
    lxSetStep('actions', 'done', `${actions.length}/${actions.length}`);

    // 3.5 炫瞳闪光段：v1.1 的挑战在动作后要求一段 RGB 反光，顺序由服务端下发。
    let finalJson = null;
    if (!cfg.lxMock) {
      try {
        const statusJson = await lxRequest(
          `/api/liveness/status?challenge_id=${encodeURIComponent(challenge.id)}`,
          undefined, 8000, 'GET');
        const sd = lxPayload(statusJson);
        const pattern = Array.isArray(sd.flash_pattern) ? sd.flash_pattern : [];
        if (sd.next_action === 'flash' || pattern.length) {
          const pat = pattern.length ? pattern : ['red', 'green', 'blue'];
          setText($('#lxChallengeMeta'), `${actions.length} 段 · 炫瞳 ${pat.length} 色`);
          lxSetStep('final', 'active', '炫瞳检测');
          lxSetStatus('running', '炫瞳检测');
          lxSetRec(true, '炫瞳检测');
          for (let attempt = 1; attempt <= 3; attempt += 1) {
            lxSetHint(`第 ${attempt}/3 次：屏幕将闪 ${pat.join(' → ')}，请正对镜头不要动`);
            await sleep(500);
            const frames = await lxFlashPhase(pat);
            S.lx.framesSent += frames.length;
            const r = await lxRequest('/api/liveness/segment', {
              challenge_id: challenge.id,
              index: actions.length,
              action: 'flash',
              frames,
            }, 60000);
            S.lx.lastSegment = lxPayload(r);
            if (typeof S.lx.lastSegment.passed === 'boolean') { finalJson = r; break; }
            // 上游明确"这段没做到"：按 retry 再来一次；其它错误直接出结论
            if (r.retry === true) {
              lxSetHint(`没检测到炫瞳光效（第 ${attempt} 次），请正对屏幕再试`);
              await sleep(800);
              continue;
            }
            finalJson = r;
            break;
          }
          lxSetRec(false, '待机');
          lxSetHint('');
        }
      } catch (err) {
        // 炫瞳段异常不掩盖真实原因：交给下面的 finalize 给"未通过"
        pushEvent('warn', `炫瞳检测异常：${esc(err.message)}`);
      }
    }

    // 4. 收尾
    lxSetStep('final', 'active', '判定中');
    lxSetStatus('running', '判定中');
    if (cfg.lxMock) {
      finalJson = await (async () => {
        await sleep(1400);
        if (lx.mockFail) {
          return { code: 0, data: { passed: false, score: 0.31, liveness_mode: 'action', guidance: '动作幅度不足，请重新核验' } };
        }
        return {
          code: 0,
          data: {
            demo: true,
            passed: false,
            score: null,
            liveness_mode: 'demo',
            reason: '演示模式不产生核验结论（本次没有提交任何真实画面）',
            frames: 0,
          },
        };
      })();
    } else if (!finalJson) {
      // 段响应里已经结算（passed 是布尔）就直接用，否则显式 finalize
      const last = S.lx.lastSegment;
      if (last && typeof last.passed === 'boolean') {
        finalJson = { data: last };
      } else {
        finalJson = await lxRequest('/api/liveness', { challenge_id: challenge.id, finalize: true }, 60000);
      }
    }

    lxRenderResult(finalJson);
    lxSetStep('final', 'done', '已完成');
  } catch (err) {
    if (token.cancelled) {
      lxSetStatus('idle', '已取消');
      lxSetStep('actions', null, '已取消');
    } else {
      lxSetStatus('error', '失败');
      toast(`活体核验失败：${err.message}`, 'danger', 6000);
      const active = $('.lx-steps li.is-active');
      if (active) {
        active.classList.remove('is-active');
        active.classList.add('is-error');
        const st = active.querySelector('.lx-step-state');
        if (st) st.textContent = '失败';
      }
    }
  } finally {
    lx.running = false;
    lxTimerStop();
    lxSetRec(false, '待机');
    lxSetHint('');
    if (start) { start.disabled = false; const s = start.querySelector('span'); if (s) s.textContent = '重新核验'; }
    lxSyncPanel();
  }
}

function lxStopCamera() {
  const video = $('#lxVideo');
  const placeholder = $('#lxPlaceholder');
  const btn = $('#btnLxCamera');
  if (S.lx.stream) {
    for (const track of S.lx.stream.getTracks()) track.stop();
    S.lx.stream = null;
  }
  if (video) { video.srcObject = null; video.hidden = true; }
  if (placeholder) placeholder.hidden = false;
  if (btn) { const s = btn.querySelector('span'); if (s) s.textContent = '启用摄像头'; }
}

async function lxToggleCamera() {
  const video = $('#lxVideo');
  const placeholder = $('#lxPlaceholder');
  const btn = $('#btnLxCamera');
  if (S.lx.stream) {
    lxStopCamera();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    toast('当前页面上下文不允许摄像头（file:// 或非安全来源）。请用 http://127.0.0.1 打开。', 'danger', 6000);
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' },
      audio: false,
    });
    S.lx.stream = stream;
    if (video) { video.srcObject = stream; video.hidden = false; }
    if (placeholder) placeholder.hidden = true;
    if (btn) { const s = btn.querySelector('span'); if (s) s.textContent = '关闭摄像头'; }
    toast('摄像头已启用', 'ok', 2200);
  } catch (err) {
    toast(`无法启用摄像头：${err.message}。可先用「模拟流程」体验。`, 'danger', 6000);
  }
}

/* ==========================================================================
 * 08b · 实时画面：本机摄像头 / 会议窗口共享
 * 只做本地预览：不采样、不上行、不参与 fused 判定
 * ========================================================================== */
const STREAM_SRC = {
  camera: { label: '摄像头', hint: '调用本机摄像头，适合一对一视频通话画面。' },
  screen: { label: '会议窗口', hint: '共享会议窗口或整个屏幕，适合多人会议画面。' },
};

const STREAM_IDLE_HINT = '画面与声音只在本机回环传输，不上传外网。';

const STREAM_ERR = {
  NotAllowedError: '已取消或拒绝授权',
  PermissionDeniedError: '浏览器拒绝了采集权限',
  NotFoundError: '未找到可用的采集设备',
  DevicesNotFoundError: '未找到可用的采集设备',
  NotReadableError: '设备被其他程序占用',
  TrackStartError: '设备被其他程序占用',
  OverconstrainedError: '设备不支持该分辨率 / 帧率',
  AbortError: '采集被中断',
  SecurityError: '当前页面来源不允许采集',
  TypeError: '没有可共享的画面源',
};

function streamEls() {
  return {
    video: $('#streamVideo'),
    frame: $('#streamFrame'),
    empty: $('#streamEmpty'),
    hud: $('#streamHud'),
    toggle: $('#btnStreamToggle'),
    full: $('#btnStreamFull'),
  };
}

function streamSetState(state, reason) {
  const { frame, empty, hud, toggle, full } = streamEls();
  S.stream.state = state;
  if (frame) frame.dataset.state = state;
  if (empty) {
    const strong = empty.querySelector('strong');
    const small = empty.querySelector('small');
    empty.hidden = state === 'live' || state === 'connecting';
    if (state === 'error' && reason) {
      if (strong) strong.textContent = '画面接入失败';
      if (small) small.textContent = reason;
    } else {
      if (strong) strong.textContent = '画面未接入';
      if (small) small.textContent = STREAM_IDLE_HINT;
    }
  }
  if (hud) hud.hidden = state !== 'live';
  if (toggle) {
    const label = toggle.querySelector('span');
    const active = state === 'live' || state === 'connecting';
    if (label) label.textContent = active ? '停止画面' : '开启画面';
    toggle.disabled = state === 'connecting';
    toggle.classList.toggle('is-active', state === 'live');
    toggle.setAttribute('aria-pressed', state === 'live' ? 'true' : 'false');
  }
  if (full) full.hidden = state !== 'live';
  const detectBtn = $('#btnDetect');
  if (detectBtn) detectBtn.disabled = state !== 'live';
  const faceBtn = $('#btnFaceBox');
  if (faceBtn) faceBtn.disabled = state !== 'live';
  if (state !== 'live') {
    faceClearAll();
  }
  setText($('#hudState'), state === 'connecting' ? 'CONNECTING' : 'LIVE');
  setText($('#hudSrc'), STREAM_SRC[S.stream.src]?.label || '摄像头');
}

function streamSyncSeg() {
  for (const btn of $$('.seg-btn[data-src]')) {
    const on = btn.dataset.src === S.stream.src;
    btn.classList.toggle('is-active', on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
}

function streamStopMeters() {
  if (S.stream.meter) { window.clearInterval(S.stream.meter); S.stream.meter = null; }
  const video = $('#streamVideo');
  if (video && S.stream.raf && video.cancelVideoFrameCallback) {
    try { video.cancelVideoFrameCallback(S.stream.raf); } catch { /* ignore */ }
  }
  S.stream.raf = 0;
  S.stream.frames = 0;
}

function streamStartMeters() {
  streamStopMeters();
  const video = $('#streamVideo');
  const track = S.stream.track;
  let delta = 0;
  if (video && video.requestVideoFrameCallback) {
    const onFrame = () => {
      if (!S.stream.stream) return;
      delta += 1;
      S.stream.raf = video.requestVideoFrameCallback(onFrame);
    };
    S.stream.raf = video.requestVideoFrameCallback(onFrame);
  }
  const paint = () => {
    const m = $('#streamVideo');
    if (!m || !S.stream.stream) return;
    const w = m.videoWidth || 0;
    const h = m.videoHeight || 0;
    setText($('#hudRes'), w && h ? `${w}×${h}` : '——');
    if (video?.requestVideoFrameCallback) {
      setText($('#hudFps'), `${delta} fps`);
    } else {
      const s = track?.getSettings?.() || {};
      setText($('#hudFps'), s.frameRate ? `≈${Math.round(s.frameRate)} fps` : '——');
    }
    delta = 0;
    const sec = Math.max(0, Math.floor((Date.now() - S.stream.startedAt) / 1000));
    const mm = String(Math.floor(sec / 60)).padStart(2, '0');
    const ss = String(sec % 60).padStart(2, '0');
    setText($('#hudDur'), `${mm}:${ss}`);
  };
  paint();
  S.stream.meter = window.setInterval(paint, 1000);
  if (video) {
    video.addEventListener('resize', paint, { once: true });
  }
}

/* ---------- 语音通道：麦克风 → 16kHz 单声道 PCM → /ws/session ---------- */
const AUD = {
  ctx: null, src: null, proc: null, sink: null, stream: null,
  buf: new Float32Array(0), seq: 0, frames: 0, running: false, error: '',
};
const AUD_CHUNK = 4000; // 250ms @ 16kHz

function audioStop(reason = '') {
  AUD.running = false;
  if (AUD.proc) {
    try { AUD.proc.onaudioprocess = null; AUD.proc.disconnect(); } catch { /* ignore */ }
  }
  if (AUD.src) { try { AUD.src.disconnect(); } catch { /* ignore */ } }
  if (AUD.sink) { try { AUD.sink.disconnect(); } catch { /* ignore */ } }
  if (AUD.stream) {
    for (const track of AUD.stream.getAudioTracks()) {
      track.onended = null;
      try { track.stop(); } catch { /* ignore */ }
    }
  }
  if (AUD.ctx) { try { AUD.ctx.close(); } catch { /* ignore */ } }
  AUD.ctx = null; AUD.src = null; AUD.proc = null; AUD.sink = null; AUD.stream = null;
  AUD.buf = new Float32Array(0);
  if (reason) pushEvent('system', `语音通道已停止：${esc(reason)}`);
}

function audioSend(floats) {
  const ws = DET.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  if (ws.bufferedAmount > 4 * 1024 * 1024) return;
  const pcm = new Int16Array(floats.length);
  for (let i = 0; i < floats.length; i += 1) {
    const v = Math.max(-1, Math.min(1, floats[i]));
    pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  AUD.seq += 1;
  AUD.frames += 1;
  // 与视频帧共用同一个 seq：页面按 seq 去重，音频用独立计数器会被当成"旧帧"丢掉。
  DET.seq += 1;
  ws.send(detectBuildFrame(1, DET.seq, { sr: 16000, ch: 1, client: 'browser-web' }, pcm.buffer));
  if (DET.sent && (AUD.frames === 1 || AUD.frames % 40 === 0)) {
    detectSetState(`检测上传中 · 已送 ${DET.sent} 帧 / 语音 ${AUD.frames} 包`, 'ok');
  }
}

/* ---- 语音失败要"看得见"：把原因常驻在卡片里，并允许手动重试 ---- */
function audioShowError(reason) {
  AUD.error = String(reason || '未知错误');
  const badge = $('#audioBackend');
  if (badge) {
    badge.className = 'badge badge-danger';
    setText(badge, '语音通道异常');
    badge.title = AUD.error;
  }
  setText($('#audioNote'), `麦克风未接入：${AUD.error}。请检查系统麦克风权限/占用，或点下方重试。`);
  const score = $('#audioScore');
  if (score) { setText(score, DASH); setDash(score, true); }
  setText($('#audioReady'), '未接入');
  ['#aLevel', '#aPeak', '#aClip', '#aFlat', '#aVoice', '#aBuffer'].forEach((id) => setText($(id), DASH));
  const fill = $('#levelFill');
  if (fill) fill.style.width = '0%';
  const row = $('#audioRetryRow');
  if (row) row.hidden = false;
}

function audioClearError() {
  AUD.error = '';
  const row = $('#audioRetryRow');
  if (row) row.hidden = true;
}

function audioResample(data, from, to) {
  if (!data.length || from === to) return data;
  const ratio = from / to;
  const n = Math.max(1, Math.floor(data.length / ratio));
  const out = new Float32Array(n);
  for (let i = 0; i < n; i += 1) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(data.length - 1, i0 + 1);
    const t = pos - i0;
    out[i] = data[i0] * (1 - t) + data[i1] * t;
  }
  return out;
}

async function audioGetMic() {
  const attempts = [
    {
      audio: {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    },
    // 某些声卡/驱动不接受上面的采样率/声道约束，退回最朴素的请求
    { audio: true, video: false },
  ];
  let last = null;
  for (const constraints of attempts) {
    try {
      return await navigator.mediaDevices.getUserMedia(constraints);
    } catch (err) {
      last = err;
      if (err?.name === 'NotAllowedError' || err?.name === 'SecurityError') break;
    }
  }
  throw last || new Error('麦克风不可用');
}

function audioPush(data) {
  if (!AUD.running) return;
  let input = data;
  // 有些设备只给 44.1k/48k；后端固定按 16k 单声道解释，必须先重采样
  const sr = AUD.ctx ? Number(AUD.ctx.sampleRate) || 16000 : 16000;
  if (sr !== 16000) input = audioResample(data, sr, 16000);
  let merged = input;
  if (AUD.buf.length) {
    merged = new Float32Array(AUD.buf.length + input.length);
    merged.set(AUD.buf, 0);
    merged.set(input, AUD.buf.length);
  }
  let offset = 0;
  while (merged.length - offset >= AUD_CHUNK) {
    audioSend(merged.subarray(offset, offset + AUD_CHUNK));
    offset += AUD_CHUNK;
  }
  AUD.buf = merged.slice(offset);
}

async function audioStart(sharedStream) {
  audioStop();
  if (!navigator.mediaDevices?.getUserMedia) {
    audioShowError('当前环境没有 mediaDevices.getUserMedia');
    return false;
  }
  let mic = sharedStream || null;
  if (!mic || !mic.getAudioTracks().length) {
    try {
      mic = await audioGetMic();
    } catch (err) {
      const why = STREAM_ERR[err?.name] || err?.message || '麦克风不可用';
      audioShowError(why);
      toast(`语音通道未接入：${why}`, 'warn', 5200);
      pushEvent('warn', `麦克风接入失败：${esc(why)}（可在语音卡片点"重试接入麦克风"）`);
      return false;
    }
  }
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return false;
    let ctx;
    try { ctx = new Ctx({ sampleRate: 16000 }); } catch { ctx = new Ctx(); }
    const src = ctx.createMediaStreamSource(mic);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const sink = ctx.createGain();
    sink.gain.value = 0; // 不回放麦克风，避免啸叫
    src.connect(proc);
    proc.connect(sink);
    sink.connect(ctx.destination);
    proc.onaudioprocess = (event) => {
      if (!AUD.running) return;
      audioPush(event.inputBuffer.getChannelData(0));
    };
    AUD.ctx = ctx;
    AUD.src = src;
    AUD.proc = proc;
    AUD.sink = sink;
    AUD.stream = mic;
    AUD.running = true;
    AUD.seq = 0;
    AUD.frames = 0;
    AUD.buf = new Float32Array(0);
    try { await ctx.resume(); } catch { /* 用户手势后通常已允许 */ }
    audioClearError();
    if (ctx.state === 'suspended') {
      pushEvent('warn', '音频上下文被浏览器挂起，开始检测时会再次尝试恢复');
    }
    for (const track of mic.getAudioTracks()) {
      track.onended = () => audioStop('麦克风已断开');
    }
    pushEvent('system', `语音通道已接入：${Math.round(ctx.sampleRate)}Hz 单声道 PCM，开始采集`);
    return true;
  } catch (err) {
    audioStop();
    const why = err?.message || String(err);
    audioShowError(why);
    toast(`语音通道初始化失败：${why}`, 'warn', 5200);
    pushEvent('warn', `语音通道初始化失败：${esc(why)}`);
    return false;
  }
}

/** 只要一条"系统声音"：壳把 getDisplayMedia 的 audio 映射成回环，视频轨白给，立刻停掉。 */
async function audioGetDesktop() {
  const md = navigator.mediaDevices;
  if (!md || !md.getDisplayMedia) return null;
  const s = await md.getDisplayMedia({ video: true, audio: true });
  s.getVideoTracks().forEach((t) => { try { t.stop(); } catch { /* 已结束 */ } });
  const tracks = s.getAudioTracks();
  if (!tracks.length) return null;
  return new MediaStream(tracks);
}

/** 会议窗口/屏幕本来带声音就用共享音轨，否则退回本机麦克风。 */
async function audioAttach(displayStream) {
  const shared = displayStream && displayStream.getAudioTracks
    ? displayStream.getAudioTracks()
    : [];
  if (shared.length) {
    const ok = await audioStart(new MediaStream(shared));
    if (ok) pushEvent('system', '已捕获共享声音（会议窗口 / 系统音频）');
    return ok;
  }
  return audioStart();
}

/* ---------- 人脸框选：默认自动框选 1 张；手动模式可框选多个并点选目标 ---------- */
const FACE = {
  manual: false,
  boxes: [], selectedId: 0, nextId: 1,
  auto: null, autoActive: false, autoHits: 0, autoMiss: 0,
  drag: null, sent: new Map(), raf: 0,
};

function faceSelected() {
  return FACE.boxes.find((b) => b.id === FACE.selectedId) || null;
}

/** 当前要送检的目标：手动模式用选中的框；否则用自动框选到的那一张脸。 */
function faceTarget() {
  if (FACE.manual) {
    const sel = faceSelected();
    return sel && sel.w > 4 && sel.h > 4 ? { kind: 'manual', box: sel, boxId: sel.id } : null;
  }
  if (FACE.autoActive && FACE.auto && FACE.auto.w > 4 && FACE.auto.h > 4) {
    return { kind: 'auto', box: FACE.auto, boxId: 0 };
  }
  return null;
}

function faceVideoMap() {
  const v = $('#streamVideo');
  if (!v || !v.videoWidth || !v.videoHeight) return null;
  const ew = v.clientWidth || 0;
  const eh = v.clientHeight || 0;
  if (!ew || !eh) return null;
  const s = Math.min(ew / v.videoWidth, eh / v.videoHeight);
  return { s, ox: (ew - v.videoWidth * s) / 2, oy: (eh - v.videoHeight * s) / 2 };
}

function faceHintSet(text) {
  const el = $('#faceHint');
  if (!el) return;
  if (!text) {
    el.classList.remove('is-on');
    el.textContent = '';
    return;
  }
  el.textContent = text;
  el.classList.add('is-on');
}

function faceSyncUi() {
  const btn = $('#btnFaceBox');
  if (btn) {
    const label = btn.querySelector('span');
    if (label) label.textContent = FACE.manual ? '退出手动框选' : '手动框选人脸';
    btn.classList.toggle('is-active', FACE.manual);
    btn.setAttribute('aria-pressed', FACE.manual ? 'true' : 'false');
  }
  const clear = $('#btnFaceClear');
  if (clear) clear.hidden = !FACE.manual || FACE.boxes.length === 0;
  const note = $('#faceBoxNote');
  if (note) {
    if (FACE.manual) {
      if (!FACE.boxes.length) {
        note.textContent = '手动框选：在画面上拖动画框（可多个）';
      } else {
        const sel = faceSelected();
        const idx = sel ? FACE.boxes.indexOf(sel) + 1 : 0;
        note.textContent = `已框选 ${FACE.boxes.length} 个 · 当前分析：${idx ? `目标 ${idx}` : '无'}`;
      }
    } else if (!DET.ws) {
      note.textContent = '自动框选：开始检测后自动框选 1 张人脸';
    } else if (FACE.autoActive) {
      note.textContent = '自动框选 1 张人脸 · 分析中';
    } else {
      note.textContent = '自动框选：正在定位人脸…';
    }
  }
  $('#faceDraw')?.classList.toggle('is-drawing', FACE.manual);
}

function faceClearAll() {
  FACE.manual = false;
  FACE.boxes = [];
  FACE.selectedId = 0;
  FACE.auto = null;
  FACE.autoActive = false;
  FACE.autoHits = 0;
  FACE.autoMiss = 0;
  FACE.drag = null;
  FACE.sent.clear();
  faceHintSet('');
  faceSyncUi();
  drawFaceOverlay();
}

function faceClearBoxes() {
  FACE.boxes = [];
  FACE.selectedId = 0;
  FACE.drag = null;
  faceHintSet('拖动框选人脸（可多个）· 点击框切换分析目标 · 右键删除');
  faceSyncUi();
  drawFaceOverlay();
}

function faceResize() {
  const c = $('#faceOverlay');
  const v = $('#streamVideo');
  if (!c || !v) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = v.clientWidth || 0;
  const h = v.clientHeight || 0;
  if (!w || !h) return;
  const bw = Math.round(w * dpr);
  const bh = Math.round(h * dpr);
  if (c.width !== bw || c.height !== bh) {
    c.width = bw;
    c.height = bh;
    c.style.width = `${w}px`;
    c.style.height = `${h}px`;
  }
}

function faceDrawBox(ctx, b, dpr, map, label, selected) {
  const x = (map.ox + b.x * map.s) * dpr;
  const y = (map.oy + b.y * map.s) * dpr;
  const w = b.w * map.s * dpr;
  const h = b.h * map.s * dpr;
  if (w < 4 || h < 4) return;
  const stale = b.lastHit && Date.now() - b.lastHit > 2600;
  ctx.save();
  ctx.lineWidth = (selected ? 2.5 : 1.6) * dpr;
  ctx.strokeStyle = selected
    ? (stale ? 'rgba(56,220,156,.55)' : 'rgba(56,220,156,.98)')
    : 'rgba(199,211,227,.65)';
  ctx.setLineDash(selected ? (stale ? [4 * dpr, 4 * dpr] : []) : [5 * dpr, 4 * dpr]);
  ctx.strokeRect(x, y, w, h);
  if (selected) {
    const L = Math.min(18 * dpr, w / 3, h / 3);
    ctx.setLineDash([]);
    ctx.lineWidth = 3 * dpr;
    ctx.strokeStyle = 'rgba(56,220,156,1)';
    for (const [cx0, cy0, dx, dy] of [
      [x, y, 1, 1], [x + w, y, -1, 1], [x, y + h, 1, -1], [x + w, y + h, -1, -1],
    ]) {
      ctx.beginPath();
      ctx.moveTo(cx0, cy0 + dy * L);
      ctx.lineTo(cx0, cy0);
      ctx.lineTo(cx0 + dx * L, cy0);
      ctx.stroke();
    }
  }
  const text = ` ${label} `;
  ctx.font = `${11 * dpr}px "Cascadia Code","Consolas",monospace`;
  const tw = ctx.measureText(text).width;
  const lx = Math.max(4 * dpr, Math.min(ctx.canvas.width - tw - 12 * dpr, x));
  const ly = Math.max(18 * dpr, y - 7 * dpr);
  ctx.fillStyle = 'rgba(6,12,22,.8)';
  ctx.fillRect(lx, ly - 15 * dpr, tw + 8 * dpr, 17 * dpr);
  ctx.fillStyle = selected ? '#bdf7dd' : '#dbe6f2';
  ctx.fillText(text, lx + 4 * dpr, ly - 3 * dpr);
  ctx.restore();
}

function drawFaceOverlay() {
  const c = $('#faceOverlay');
  if (!c) return;
  faceResize();
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const ctx = c.getContext('2d');
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, c.width, c.height);
  if (!S.stream.stream) return;
  const map = faceVideoMap();
  if (!map) return;

  if (FACE.manual && FACE.drag) {
    const x = Math.min(FACE.drag.px0, FACE.drag.px1) * dpr;
    const y = Math.min(FACE.drag.py0, FACE.drag.py1) * dpr;
    const w = Math.abs(FACE.drag.px1 - FACE.drag.px0) * dpr;
    const h = Math.abs(FACE.drag.py1 - FACE.drag.py0) * dpr;
    ctx.save();
    ctx.lineWidth = 2 * dpr;
    ctx.strokeStyle = 'rgba(20,160,190,.95)';
    ctx.setLineDash([6 * dpr, 4 * dpr]);
    ctx.strokeRect(x, y, w, h);
    ctx.restore();
  }

  if (FACE.manual) {
    FACE.boxes.forEach((b, i) => {
      const sel = b.id === FACE.selectedId;
      faceDrawBox(ctx, b, dpr, map, `目标 ${i + 1}${sel ? ' · 分析中' : ''}${b.px ? ` · ${b.px}px` : ''}`, sel);
    });
    return;
  }

  // 自动模式：只画服务端自动框选到的那一张脸
  if (FACE.auto && (FACE.autoActive || Date.now() - (FACE.auto.lastHit || 0) < 2600)) {
    const label = `自动框选${FACE.autoActive ? ' · 分析中' : ''}${FACE.auto.px ? ` · ${FACE.auto.px}px` : ''}`;
    faceDrawBox(ctx, FACE.auto, dpr, map, label, true);
  }
}

function faceLoop() {
  FACE.raf = window.requestAnimationFrame(() => {
    faceLoop();
    drawFaceOverlay();
  });
}

function faceStartLoop() {
  if (!FACE.raf) faceLoop();
}

function faceStopLoop() {
  if (FACE.raf) {
    window.cancelAnimationFrame(FACE.raf);
    FACE.raf = 0;
  }
}

function facePointerPos(ev) {
  const layer = $('#faceDraw');
  const v = $('#streamVideo');
  if (!layer || !v || !v.videoWidth) return null;
  const rect = layer.getBoundingClientRect();
  const map = faceVideoMap();
  if (!map) return null;
  const px = ev.clientX - rect.left;
  const py = ev.clientY - rect.top;
  const vx = (px - map.ox) / map.s;
  const vy = (py - map.oy) / map.s;
  return { px, py, vx, vy };
}

function faceHitTest(vx, vy) {
  for (let i = FACE.boxes.length - 1; i >= 0; i -= 1) {
    const b = FACE.boxes[i];
    if (vx >= b.x && vx <= b.x + b.w && vy >= b.y && vy <= b.y + b.h) return b;
  }
  return null;
}

function facePointerDown(ev) {
  if (ev.button !== 0 || !FACE.manual) return;
  const p = facePointerPos(ev);
  if (!p) return;
  ev.preventDefault();
  const layer = $('#faceDraw');
  try { layer?.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
  FACE.drag = { x0: p.vx, y0: p.vy, px0: p.px, py0: p.py, px1: p.px, py1: p.py, moved: false };
}

function facePointerMove(ev) {
  if (!FACE.drag) return;
  const p = facePointerPos(ev);
  if (!p) return;
  FACE.drag.px1 = p.px;
  FACE.drag.py1 = p.py;
  if (Math.abs(p.px - FACE.drag.px0) + Math.abs(p.py - FACE.drag.py0) > 6) FACE.drag.moved = true;
}

function facePointerUp(ev) {
  const drag = FACE.drag;
  FACE.drag = null;
  if (!drag) return;
  try { $('#faceDraw')?.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
  if (!drag.moved) {
    const hit = faceHitTest(drag.x0, drag.y0);
    if (hit) {
      FACE.selectedId = hit.id;
      faceSyncUi();
    } else {
      faceSyncUi();
    }
    drawFaceOverlay();
    return;
  }
  const p = facePointerPos(ev);
  const x1 = p ? p.vx : drag.x0;
  const y1 = p ? p.vy : drag.y0;
  const v = $('#streamVideo');
  const vw = v?.videoWidth || 0;
  const vh = v?.videoHeight || 0;
  let x = Math.min(drag.x0, x1);
  let y = Math.min(drag.y0, y1);
  let w = Math.abs(x1 - drag.x0);
  let h = Math.abs(y1 - drag.y0);
  x = Math.max(0, Math.min(vw - 2, x));
  y = Math.max(0, Math.min(vh - 2, y));
  w = Math.max(2, Math.min(vw - x, w));
  h = Math.max(2, Math.min(vh - y, h));
  if (w < 20 || h < 20) {
    drawFaceOverlay();
    return;
  }
  const box = { id: FACE.nextId++, x, y, w, h, px: 0, lastHit: 0, miss: 0 };
  FACE.boxes.push(box);
  FACE.selectedId = box.id;
  faceSyncUi();
  drawFaceOverlay();
  toast(`已框选目标 ${FACE.boxes.length}，将分析这一张人脸`, 'ok', 2200);
  pushEvent('system', `已手动框选人脸：目标 ${FACE.boxes.length}`);
}

function faceContextMenu(ev) {
  if (!FACE.manual) return;
  const p = facePointerPos(ev);
  if (!p) return;
  const hit = faceHitTest(p.vx, p.vy);
  if (!hit) return;
  ev.preventDefault();
  FACE.boxes = FACE.boxes.filter((b) => b.id !== hit.id);
  if (FACE.selectedId === hit.id) {
    FACE.selectedId = FACE.boxes.length ? FACE.boxes[0].id : 0;
  }
  faceSyncUi();
  drawFaceOverlay();
}

function faceToggleManual() {
  if (!S.stream.stream) {
    toast('先点「开启画面」接入摄像头或会议窗口', 'warn', 3400);
    return;
  }
  if (FACE.manual) {
    faceClearAll();
    faceHintSet(DET.ws ? '已恢复自动框选，正在自动定位人脸…' : '');
    faceSyncUi();
    toast('已退出手动框选，恢复自动框选 1 张人脸', 'info', 2600);
    return;
  }
  FACE.manual = true;
  FACE.auto = null;
  FACE.autoActive = false;
  FACE.autoHits = 0;
  FACE.autoMiss = 0;
  FACE.drag = null;
  faceHintSet('拖动框选人脸（可多个）· 点击框切换分析目标 · 右键删除');
  faceSyncUi();
  drawFaceOverlay();
  toast('手动框选：在画面上拖动画框，可框多个', 'info', 2400);
}

function faceHandleReply(msg) {
  const f = msg && msg.face;
  if (!f) return;
  const sent = FACE.sent.get(msg.seq);
  if (sent) FACE.sent.delete(msg.seq);
  if (!sent) return;
  const hasBox = Array.isArray(f.box) && f.box.length === 4;
  if (sent.kind === 'manual') {
    const box = FACE.boxes.find((b) => b.id === sent.boxId);
    if (!box) return;
    if (hasBox) {
      const sx = sent.src.w / Math.max(1, sent.w);
      const sy = sent.src.h / Math.max(1, sent.h);
      const raw = {
        x: sent.src.x + Number(f.box[0]) * sx,
        y: sent.src.y + Number(f.box[1]) * sy,
        w: Math.max(1, Number(f.box[2]) * sx),
        h: Math.max(1, Number(f.box[3]) * sy),
      };
      if (raw.w >= 6 && raw.h >= 6) {
        box.x += (raw.x - box.x) * 0.5;
        box.y += (raw.y - box.y) * 0.5;
        box.w += (raw.w - box.w) * 0.5;
        box.h += (raw.h - box.h) * 0.5;
        box.px = Math.round(Number(f.face_px || Math.min(raw.w, raw.h)) * sx);
        box.lastHit = Date.now();
        box.miss = 0;
        return;
      }
    }
    box.miss = (box.miss || 0) + 1;
    return;
  }
  if (sent.kind !== 'auto' || FACE.manual) return;
  if (hasBox) {
    const sx = sent.src.w / Math.max(1, sent.w);
    const sy = sent.src.h / Math.max(1, sent.h);
    const raw = {
      x: sent.src.x + Number(f.box[0]) * sx,
      y: sent.src.y + Number(f.box[1]) * sy,
      w: Math.max(1, Number(f.box[2]) * sx),
      h: Math.max(1, Number(f.box[3]) * sy),
    };
    if (raw.w >= 6 && raw.h >= 6) {
      const prev = FACE.auto;
      FACE.auto = prev
        ? {
            x: prev.x + (raw.x - prev.x) * 0.5,
            y: prev.y + (raw.y - prev.y) * 0.5,
            w: prev.w + (raw.w - prev.w) * 0.5,
            h: prev.h + (raw.h - prev.h) * 0.5,
          }
        : raw;
      FACE.auto.px = Math.round(Number(f.face_px || Math.min(raw.w, raw.h)) * sx);
      FACE.auto.lastHit = Date.now();
      FACE.autoMiss = 0;
      FACE.autoHits += 1;
      if (!FACE.autoActive && FACE.autoHits >= 2) {
        FACE.autoActive = true;
        faceHintSet('');
      }
      faceSyncUi();
      return;
    }
  }
  // 自动模式没框到脸：短时间保留旧框，超过 2.2s 退回整帧重新定位
  if (FACE.auto && Date.now() - (FACE.auto.lastHit || 0) > 2200) {
    FACE.auto = null;
    FACE.autoActive = false;
    FACE.autoHits = 0;
    faceHintSet('未发现人脸，正在自动定位…');
    faceSyncUi();
  } else if (FACE.autoActive) {
    FACE.autoMiss += 1;
  }
}


function streamStop(reason, quiet = false) {
  if (DET.ws || DET.timer) detectStop('画面已停止，检测同时结束', true);
  audioStop();
  audioClearError();
  faceStopLoop();
  faceClearAll();
  const { video } = streamEls();
  const st = S.stream;
  if (st.stream) {
    for (const track of st.stream.getTracks()) {
      track.onended = null;
      try { track.stop(); } catch { /* ignore */ }
    }
    st.stream = null;
  }
  st.track = null;
  st.startedAt = 0;
  streamStopMeters();
  if (video) {
    try { video.pause(); } catch { /* ignore */ }
    video.srcObject = null;
  }
  streamSetState('idle');
  if (reason && !quiet) {
    toast(reason, 'info', 3400);
    pushEvent('system', `实时画面已断开：${esc(reason)}`);
  }
}

async function streamStart(src) {
  const { video } = streamEls();
  if (!video) return;
  if (S.stream.stream) streamStop('正在切换画面源…', true);
  const wantScreen = (src || S.stream.src) === 'screen';
  S.stream.src = wantScreen ? 'screen' : 'camera';
  streamSyncSeg();
  streamSetState('connecting');

  const md = navigator.mediaDevices;
  const canCapture = wantScreen ? !!md?.getDisplayMedia : !!md?.getUserMedia;
  if (!canCapture) {
    const why = window.isSecureContext === false
      ? '当前页面不是安全来源（请用 http://127.0.0.1 或 https 打开），浏览器禁止采集画面。'
      : '当前浏览器不支持该采集方式（会议窗口共享需要 Chrome / Edge 等桌面浏览器）。';
    streamSetState('error', why);
    toast(why, 'danger', 6500);
    return;
  }

  try {
    let stream;
    let desktopAudio = null;
    if (wantScreen) {
      // 会议窗口/屏幕：尽量把共享声音一起要来；浏览器不支持音频时退回纯视频
      try {
        stream = await md.getDisplayMedia({
          video: { frameRate: { ideal: 30, max: 30 } },
          audio: true,
        });
      } catch (err) {
        if (err?.name === 'NotAllowedError' || err?.name === 'AbortError') throw err;
        stream = await md.getDisplayMedia({ video: { frameRate: { ideal: 30, max: 30 } } });
      }
    } else {
      stream = await md.getUserMedia({
        video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30, max: 30 }, facingMode: 'user' },
        audio: false,
      });
      // 摄像头不带音轨：桌面声音只能从 getDisplayMedia 拿（壳里映射成系统回环）。
      // 拿不到就让下面退回麦克风，行为与以前一致。
      try { desktopAudio = await audioGetDesktop(); } catch { desktopAudio = null; }
    }
    S.stream.stream = stream;
    S.stream.track = stream.getVideoTracks()[0] || null;
    S.stream.startedAt = Date.now();
    video.muted = true;
    video.srcObject = stream;
    try { await video.play(); } catch { /* 自动播放策略兜底：静音流通常可直接播放 */ }
    if (S.stream.track) {
      S.stream.track.onended = () => {
        if (S.stream.stream) streamStop('画面源已结束（对方停止共享或设备断开）');
      };
    }
    streamSetState('live');
    streamStartMeters();
    faceResize();
    faceStartLoop();
    pushEvent('system', `实时画面已接入：<b>${esc(STREAM_SRC[S.stream.src].label)}</b> · 本地预览`);
    audioAttach(desktopAudio || stream).then((ok) => {
      if (!ok) pushEvent('system', '语音通道未接入（麦克风未授权或不可用）');
    }).catch(() => { /* 语音失败不影响画面 */ });
    toast(`已接入${STREAM_SRC[S.stream.src].label}画面`, 'ok', 2400);
  } catch (err) {
    S.stream.stream = null;
    S.stream.track = null;
    const reason = STREAM_ERR[err?.name] || err?.message || '未知错误';
    const msg = `接入${STREAM_SRC[S.stream.src].label}失败：${reason}`;
    streamSetState('error', `${msg}。可换一路来源或检查浏览器权限后重试。`);
    toast(msg, 'danger', 6000);
  }
}

function streamToggle() {
  if (S.stream.stream) streamStop('已手动停止画面');
  else streamStart(S.stream.src);
}

function streamFullscreen() {
  const frame = $('#streamFrame');
  if (!frame) return;
  if (document.fullscreenElement === frame) {
    document.exitFullscreen?.();
    return;
  }
  const req = frame.requestFullscreen || frame.webkitRequestFullscreen;
  if (!req) { toast('当前浏览器不支持画面全屏', 'warn', 3000); return; }
  Promise.resolve(req.call(frame)).catch(() => toast('画面全屏被浏览器拒绝', 'warn', 3000));
}

/* ==========================================================================
 * 08c · 浏览器画面实时检测：把当前预览帧按约 5fps 送上 /ws/session
 * 服务端会建一个真实会话，照常跑复核并通过 /ws/view 广播分数；
 * 大卡、曲线、告警仍然由实时流驱动，这里只负责“把画面送上去”。
 * ========================================================================== */
const DET = {
  ws: null, seq: 0, timer: null, busy: false,
  canvas: null, ctx: null, sent: 0, t0: 0, frames: 0,
  // 画面静止检测（最新后端 L2「非实时」这条轴的输入）：48x27 灰度帧间差
  sample: null, sampleCtx: null, lum: null, staticSec: 0, lastT: 0,
};

/* 量「画面已经静止了多少秒」并换算成 static_s 上行。
   判据与官方采集端 client/capture.py 对齐（同一套阈值）：
     mean|Δ| < 0.35  → 静止计时累加
     mean|Δ| > 0.80  → 归零（真的在动）
     中间带          → 缓慢回退（避免压缩噪声把计时卡住）
   服务端在 static_s >= 3 时直接判「非实时」（静态图/回放/冻结帧），
   这是压过所有分数的物理事实；以前页面固定送 0，等于把这条轴关掉了。 */
function detectStaticSec(video) {
  try {
    if (!DET.sample) {
      DET.sample = document.createElement('canvas');
      DET.sample.width = 48;
      DET.sample.height = 27;
      DET.sampleCtx = DET.sample.getContext('2d', { willReadFrequently: true });
    }
    DET.sampleCtx.drawImage(video, 0, 0, 48, 27);
    const data = DET.sampleCtx.getImageData(0, 0, 48, 27).data;
    const n = 48 * 27;
    const lum = new Float32Array(n);
    for (let i = 0, j = 0; j < n; i += 4, j += 1) {
      lum[j] = data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114;
    }
    const now = performance.now();
    if (!DET.lum) {
      DET.lum = lum;
      DET.lastT = now;
      DET.staticSec = 0;
      return 0;
    }
    let sum = 0;
    for (let j = 0; j < n; j += 1) sum += Math.abs(lum[j] - DET.lum[j]);
    const diff = sum / n;
    const dt = Math.max(0.001, (now - DET.lastT) / 1000);
    DET.lum = lum;
    DET.lastT = now;
    // 标签页被挂起/切走时 setInterval 会被节流，dt 会变成几十秒；
    // 这期间没有真实观测，不能把空档算成「静止」。
    if (dt > 1.5) {
      DET.staticSec = 0;
      return 0;
    }
    if (diff < 0.35) DET.staticSec += dt;
    else if (diff > 0.8) DET.staticSec = 0;
    else DET.staticSec = Math.max(0, DET.staticSec - dt);
    return DET.staticSec;
  } catch {
    return 0;
  }
}

function detectSetState(text, tone = '') {
  const el = $('#detectState');
  if (!el) return;
  el.textContent = text;
  el.dataset.tone = tone;
}

function detectBuildFrame(mtype, seq, meta, payload) {
  const metaBytes = new TextEncoder().encode(JSON.stringify(meta || {}));
  const buf = new ArrayBuffer(20 + metaBytes.length + payload.byteLength);
  const dv = new DataView(buf);
  new Uint8Array(buf, 0, 4).set([0x53, 0x56, 0x30, 0x32]); // "SV02"
  dv.setUint8(4, mtype);
  dv.setUint8(5, 0);
  dv.setUint32(6, seq >>> 0, true);
  dv.setBigUint64(10, BigInt(Math.max(0, Math.round(performance.now()))), true);
  dv.setUint16(18, metaBytes.length, true);
  new Uint8Array(buf, 20, metaBytes.length).set(metaBytes);
  new Uint8Array(buf, 20 + metaBytes.length).set(new Uint8Array(payload));
  return buf;
}

function detectUrl() {
  const base = effectiveBase() || location.origin;
  const u = new URL(base, location.origin);
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  u.pathname = '/ws/session';
  u.search = `?token=${encodeURIComponent(cfg.token || '')}`;
  return u.toString();
}

function detectStop(reason = '', quiet = false) {
  if (DET.timer) { window.clearInterval(DET.timer); DET.timer = null; }
  const ws = DET.ws;
  DET.ws = null;
  FACE.sent.clear();
  DET.lum = null;
  DET.staticSec = 0;
  DET.lastT = 0;
  FACE.drag = null;
  FACE.auto = null;
  FACE.autoActive = false;
  FACE.autoHits = 0;
  FACE.autoMiss = 0;
  faceHintSet(FACE.manual ? '拖动框选人脸（可多个）· 点击框切换分析目标 · 右键删除' : '');
  faceSyncUi();
  if (ws && ws.readyState === WebSocket.OPEN) {
    // 先发一条 JSON 控制消息让服务端立刻收尾（服务端见到 type=bye 就断开循环），
    // 不依赖浏览器 close 握手——实测只调 ws.close() 时，服务端会话可能继续挂着，
    // 再点“开始检测”就会多出一个“在场”会话。
    try { ws.send(JSON.stringify({ type: 'bye' })); } catch { /* ignore */ }
    try { ws.send(detectBuildFrame(5, DET.seq + 1, {}, new ArrayBuffer(0))); } catch { /* ignore */ }
    try { ws.close(1000, 'stop'); } catch { /* ignore */ }
  }
  const btn = $('#btnDetect');
  if (btn) {
    const label = btn.querySelector('span');
    if (label) label.textContent = '开始检测';
    btn.classList.remove('is-active');
  }
  detectSetState(DET.sent ? `检测已停止 · 本次上传 ${DET.sent} 帧` : '检测未启动 · 点「开始检测」把当前画面送服务端实时判定');
  if (reason && !quiet) toast(reason, 'info', 3200);
}

function detectTick() {
  const video = $('#streamVideo');
  const ws = DET.ws;
  if (!video || !ws || ws.readyState !== WebSocket.OPEN) return;
  if (!video.videoWidth || !video.videoHeight || DET.busy) return;
  if (ws.bufferedAmount > 4 * 1024 * 1024) return;

  if (!DET.canvas) {
    DET.canvas = document.createElement('canvas');
    DET.ctx = DET.canvas.getContext('2d');
  }
  // 自动模式：服务端框到脸后用那张脸的 ROI；手动模式：用选中的手动框
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  const target = faceTarget();
  const useRoi = !!target;
  const tbox = target ? target.box : null;
  let src = { x: 0, y: 0, w: vw, h: vh };
  if (useRoi && tbox) {
    const cx = tbox.x + tbox.w / 2;
    const cy = tbox.y + tbox.h / 2;
    const side = Math.max(96, Math.min(Math.max(tbox.w, tbox.h) * 1.8, Math.max(vw, vh)));
    const sx0 = Math.max(0, Math.min(vw - 1, Math.round(cx - side / 2)));
    const sy0 = Math.max(0, Math.min(vh - 1, Math.round(cy - side / 2)));
    src = {
      x: sx0,
      y: sy0,
      w: Math.max(2, Math.min(vw - sx0, Math.round(side))),
      h: Math.max(2, Math.min(vh - sy0, Math.round(side))),
    };
  }
  const maxW = useRoi ? 480 : 960;
  const scale = Math.min(1, maxW / src.w);
  const w = Math.max(2, Math.round(src.w * scale));
  const h = Math.max(2, Math.round(src.h * scale));
  if (DET.canvas.width !== w || DET.canvas.height !== h) {
    DET.canvas.width = w;
    DET.canvas.height = h;
  }
  DET.ctx.drawImage(video, src.x, src.y, src.w, src.h, 0, 0, w, h);
  const staticSec = detectStaticSec(video);
  const baseMeta = { static_s: Math.round(staticSec * 10) / 10, client: 'browser-web' };
  if (useRoi && tbox) {
    baseMeta.face_box = [0, 0, w, h];
    baseMeta.face_px = Math.max(1, Math.round((tbox.px || Math.min(tbox.w, tbox.h)) * scale));
    baseMeta.roi = true;
  }
  const kind = FACE.manual ? 'manual' : 'auto';
  const boxId = target && target.kind === 'manual' ? target.boxId : 0;
  DET.busy = true;
  DET.canvas.toBlob((blob) => {
    DET.busy = false;
    if (!blob || !DET.ws || DET.ws.readyState !== WebSocket.OPEN) return;
    blob.arrayBuffer().then((buf) => {
      if (!DET.ws || DET.ws.readyState !== WebSocket.OPEN) return;
      DET.seq += 1;
      DET.sent += 1;
      FACE.sent.set(DET.seq, { src, w, h, boxId, kind });
      if (FACE.sent.size > 40) {
        const first = FACE.sent.keys().next().value;
        FACE.sent.delete(first);
      }
      DET.ws.send(detectBuildFrame(2, DET.seq, baseMeta, buf));
      if (DET.sent === 1 || DET.sent % 25 === 0) {
        detectSetState(`检测上传中 · 已送 ${DET.sent} 帧`, 'ok');
      }
    }).catch(() => { /* ignore */ });
  }, 'image/jpeg', 0.78);
}

function detectStart() {
  if (DET.ws) return;
  if (!S.stream.stream) {
    toast('先点「开启画面」接入摄像头或会议窗口，再开始检测', 'warn', 3600);
    return;
  }
  // 麦克风可能在"开启画面"时被占用/拒绝；开始检测时再补挂一次
  if (!AUD.running) {
    audioAttach(S.stream.stream).then((ok) => {
      if (!ok) pushEvent('warn', '检测开始时补挂麦克风失败，语音通道仍不可用（可在语音卡片重试）');
    }).catch(() => { /* ignore */ });
  } else if (AUD.ctx && AUD.ctx.state === 'suspended') {
    try { AUD.ctx.resume(); } catch { /* ignore */ }
  }
  // 手动框选的选择保留；自动模式每次开始检测都重新定位一张人脸
  FACE.auto = null;
  FACE.autoActive = false;
  FACE.autoHits = 0;
  FACE.autoMiss = 0;
  FACE.sent.clear();
  if (!FACE.manual) faceHintSet('正在自动定位人脸…');
  faceSyncUi();
  detectSetState('检测连接中…', 'warn');
  let ws;
  try {
    ws = new WebSocket(detectUrl());
  } catch (err) {
    detectSetState('检测连接失败');
    toast(`检测通道连接失败：${err.message}`, 'danger', 5000);
    return;
  }
  ws.binaryType = 'arraybuffer';
  DET.ws = ws;
  DET.seq = 0;
  DET.sent = 0;
  DET.t0 = Date.now();

  ws.onopen = () => {
    if (DET.ws !== ws) return;
    DET.seq += 1;
    ws.send(detectBuildFrame(4, DET.seq, { fps: 5, audio_window_s: 4.0, audio: true, client: 'browser-web' }, new ArrayBuffer(0)));
    DET.timer = window.setInterval(detectTick, 200);
    const btn = $('#btnDetect');
    if (btn) {
      const label = btn.querySelector('span');
      if (label) label.textContent = '停止检测';
      btn.classList.add('is-active');
    }
    detectSetState('检测上传中 · 等待服务端建会话', 'ok');
    pushEvent('system', '浏览器画面已接入实时检测（约 5fps）');
  };

  ws.onmessage = (event) => {
    let msg = null;
    try { msg = JSON.parse(event.data); } catch { return; }
    if (msg && msg.face) faceHandleReply(msg);
    if (msg && msg.error) {
      detectSetState(`服务端错误：${String(msg.error).slice(0, 40)}`);
    } else if (msg && msg.type === 'hello') {
      detectSetState('检测上传中 · 服务端已建会话', 'ok');
    }
  };

  ws.onerror = () => {
    if (DET.ws === ws) detectSetState('检测连接异常');
  };

  ws.onclose = (event) => {
    if (DET.ws !== ws) return;
    const why = event.code === 4401 ? 'token 无效' : event.code === 4429 ? '会话数超限' : '';
    detectStop(why ? `检测已断开：${why}` : '检测通道已断开');
  };
}

function detectToggle() {
  if (DET.ws) detectStop('已手动停止检测');
  else detectStart();
}

function bindStream() {
  $('#btnStreamToggle')?.addEventListener('click', streamToggle);
  $('#btnDetect')?.addEventListener('click', detectToggle);
  $('#btnStreamFull')?.addEventListener('click', streamFullscreen);
  $('#btnFaceBox')?.addEventListener('click', faceToggleManual);
  $('#btnFaceClear')?.addEventListener('click', () => {
    faceClearBoxes();
    toast('已清空框选，可重新画框', 'info', 2000);
  });
  const drawLayer = $('#faceDraw');
  drawLayer?.addEventListener('pointerdown', facePointerDown);
  drawLayer?.addEventListener('pointermove', facePointerMove);
  drawLayer?.addEventListener('pointerup', facePointerUp);
  drawLayer?.addEventListener('pointercancel', () => { FACE.drag = null; });
  drawLayer?.addEventListener('contextmenu', faceContextMenu);
  $('#btnAudioRetry')?.addEventListener('click', () => {
    if (!S.stream.stream) {
      toast('先点「开启画面」接入摄像头或会议窗口，再重试麦克风', 'warn', 3400);
      return;
    }
    audioAttach(S.stream.stream).then((ok) => {
      toast(ok ? '麦克风已接入，语音通道开始采集' : '麦克风仍未接入，请检查系统权限/设备占用',
        ok ? 'ok' : 'warn', 3200);
    }).catch(() => { /* ignore */ });
  });
  for (const btn of $$('.seg-btn[data-src]')) {
    btn.addEventListener('click', () => {
      const next = btn.dataset.src === 'screen' ? 'screen' : 'camera';
      if (next === S.stream.src) return;
      S.stream.src = next;
      streamSyncSeg();
      if (S.stream.stream) {
        streamStart(next);
      } else {
        streamSetState('idle');
        toast(`画面来源已切换为「${STREAM_SRC[next].label}」，点「开启画面」接入`, 'info', 3000);
      }
    });
  }
  const frame = $('#streamFrame');
  frame?.addEventListener('dblclick', () => { if (S.stream.stream) streamFullscreen(); });
  window.addEventListener('pagehide', () => { if (S.stream.stream) streamStop('', true); });
  streamSyncSeg();
  streamSetState('idle');
  faceSyncUi();
}

/* ---------- 演示引擎 ---------- */
function demoHealthData() {
  return {
    ok: true,
    version: '0.2',
    uptime_s: 1832 + (Date.now() - S.demo.t0) / 1000,
    sessions: 2,
    face_backend: 'plugin',
    recheck_backend: 'plugin',
    audio_recheck_backend: 'off',
  };
}

function demoModelData() {
  return {
    protocol: '0.2',
    demo_scores: true,
    face: {
      backend: 'plugin',
      available: true,
      reason: '',
      config: { fps: 12, max_width: 384, min_face_px: 96, roi_min_px: 160 },
      info: { model: 'ViT-Deepfake INT8', input: '224×224', train_domain: 'FaceForensics++ / 自采会议画面', version: '0.2.1' },
    },
    audio: { backend: 'off', available: false, reason: '未接入', config: { window_s: 2 } },
    fusion: { ema_alpha: 0.35, enter_p: 0.8, exit_p: 0.55, enter_hits: 3, cooldown_s: 10.0 },
    recheck: { backend: 'plugin', available: true, reason: '', config: { interval_s: 3.0, window_frames: 8, min_new_frames: 8, timeout_ms: 6000 } },
  };
}

function demoRecentData() {
  const now = Date.now() / 1000;
  return [
    {
      sid: 'f9c210', duration_s: 184.2, face_frames: 2210, audio_frames: 92, faces_done: 2188, faces_dropped: 12,
      faces_no_result: 10, contract_errors: 0, last_contract_error: '', bytes_in: 22413312, kbps_in: 974, audio_kbps: 31.5,
      face_fps: 11.9, latency_p50_ms: 12.6, latency_p95_ms: 21.4, grades: { 0: 1742, 1: 386, 2: 60 }, degraded_ratio: 0.2,
      small_face_frames: 8, grade_skipped: 6,
      recheck: { runs: 7, ok: 7, timeouts: 0, skipped: 2, last_round_id: 7 },
      audio_recheck: { runs: 0, ok: 0, timeouts: 0 },
      _demoEndedAt: now - 600,
    },
    {
      sid: 'b7e4d1', duration_s: 96.0, face_frames: 1120, audio_frames: 48, faces_done: 1102, faces_dropped: 18,
      faces_no_result: 0, contract_errors: 2, last_contract_error: 'bbox out of range: x+w=401 > 384',
      bytes_in: 10952294, kbps_in: 912, audio_kbps: 30.9, face_fps: 11.5, latency_p50_ms: 13.4,
      latency_p95_ms: 28.1, grades: { 0: 540, 1: 422, 2: 140 }, degraded_ratio: 0.42, small_face_frames: 31, grade_skipped: 2,
      recheck: { runs: 4, ok: 3, timeouts: 1, skipped: 1, last_round_id: 4 },
      audio_recheck: { runs: 0, ok: 0, timeouts: 0 },
      _demoEndedAt: now - 2400,
    },
    {
      sid: '7a0c92', duration_s: 41.6, face_frames: 492, audio_frames: 20, faces_done: 470, faces_dropped: 22,
      faces_no_result: 0, contract_errors: 0, last_contract_error: '', bytes_in: 4669440, kbps_in: 902, audio_kbps: 30.4,
      face_fps: 11.2, latency_p50_ms: 14.1, latency_p95_ms: 26.7, grades: { 0: 388, 1: 74, 2: 8 }, degraded_ratio: 0.17,
      small_face_frames: 3, grade_skipped: 0,
      recheck: { runs: 2, ok: 2, timeouts: 0, skipped: 0, last_round_id: 2 },
      audio_recheck: { runs: 0, ok: 0, timeouts: 0 },
      _demoEndedAt: now - 5400,
    },
  ];
}

function demoSummaryFor(sid, elapsed, variant) {
  const main = variant !== 'calm';
  const grade2 = main ? Math.round(Math.max(0, elapsed - 18) * 4) : 20;
  const grade1 = main ? 140 : 120;
  const grade0 = Math.max(0, Math.round(main ? 700 - elapsed * 8 : 900));
  return {
    sid,
    duration_s: Math.round(Math.max(1, elapsed + (main ? 0 : 36)) * 10) / 10,
    face_frames: Math.round(elapsed * 11.7),
    audio_frames: Math.round(elapsed / 2),
    faces_done: Math.round(elapsed * 11.5),
    faces_dropped: 4,
    faces_no_result: 0,
    contract_errors: 0,
    last_contract_error: '',
    bytes_in: Math.round(elapsed * 94000),
    kbps_in: 940,
    audio_kbps: 30.8,
    face_fps: 11.7,
    latency_p50_ms: 12.7,
    latency_p95_ms: 22.3,
    grades: { 0: grade0, 1: grade1, 2: grade2 },
    degraded_ratio: Math.min(0.6, (grade1 + grade2) / Math.max(1, grade0 + grade1 + grade2)),
    small_face_frames: 2,
    grade_skipped: 1,
    recheck: main ? { runs: S.demo.round, ok: S.demo.round, timeouts: 0, skipped: 1, last_round_id: S.demo.round } : { runs: 0, ok: 0, timeouts: 0 },
    audio_recheck: { runs: 0, ok: 0, timeouts: 0 },
  };
}

function demoFrameFor(index, elapsed) {
  const sid = DEMO_SIDS[index];
  const calm = index === 1;
  const local = (elapsed + (calm ? 23 : 0)) % 48;
  const cycle = Math.floor((elapsed + (calm ? 23 : 0)) / 48);
  let state;
  let level;
  let ema;
  let hits = 0;
  let need = 3;
  let grade = 0;
  let evidence;
  let note = '';

  if (calm) {
    if (local < 5) {
      state = 'insufficient'; level = 'unknown'; ema = 0; grade = -1;
      note = '人脸过小，本帧未评估。';
    } else if (local < 14) {
      state = 'ok'; level = 'low'; ema = 0.16 + Math.sin(local) * 0.03; grade = 1;
    } else if (local < 22) {
      state = 'ok'; level = 'grey'; ema = 0.58 + Math.sin(local) * 0.02; grade = 1;
    } else {
      state = 'ok'; level = 'low'; ema = 0.21 + Math.sin(local) * 0.04; grade = 0;
    }
  } else if (local < 9) {
    state = 'ok'; level = 'low'; ema = 0.13 + Math.sin(local * 1.7) * 0.02; grade = 0;
  } else if (local < 18) {
    state = 'ok'; level = 'grey'; ema = 0.59 + Math.sin(local) * 0.025; grade = 1;
  } else if (local < 26) {
    state = 'watching'; level = 'grey';
    const prog = (local - 18) / 8;
    ema = 0.68 + prog * 0.12;
    hits = Math.min(3, 1 + Math.floor(prog * 3));
    need = 3;
    grade = 2;
    evidence = 'weak';
    note = '画面被明显磨皮/降噪，本帧证据已衰减。';
  } else if (local < 34) {
    state = 'gated'; level = 'high'; ema = 0.89 + Math.sin(local * 2) * 0.015; hits = 4; need = 4; grade = 2;
    evidence = 'weak';
    note = '复核已升级，画面被明显磨皮/降噪，本帧证据已衰减。';
  } else if (local < 41) {
    state = 'ok'; level = 'grey'; ema = 0.6 + Math.sin(local) * 0.02; grade = 1;
  } else {
    state = 'ok'; level = 'low'; ema = 0.15 + Math.sin(local) * 0.03; grade = 0;
  }

  // 模拟服务端的 EMA 平滑，避免曲线在剧本换段时出现不自然的垂直跳变
  if (state === 'insufficient') {
    ema = 0;
    S.demo.ema.set(sid, 0);
  } else {
    const prevEma = S.demo.ema.get(sid);
    ema = prevEma === undefined ? ema : prevEma + (ema - prevEma) * 0.35;
    ema = Math.round(ema * 10000) / 10000;
    S.demo.ema.set(sid, ema);
    // 让 level 与平滑后的分数保持自洽（真实服务端的 level 也是按平滑分落区的）
    if (state === 'ok' || state === 'watching') {
      level = ema < 0.55 ? 'low' : ema < 0.8 ? 'grey' : 'high';
    }
  }

  const factor = grade === 2 ? 0.5 : grade === 1 ? 0.85 : 1.0;
  const gradeName = grade === 2 ? '明显磨皮/降噪' : grade === 1 ? '轻微平滑' : grade === 0 ? '清晰' : '未评估';
  const pFake = state === 'insufficient' ? null : clamp(ema + Math.sin(elapsed * 3.7) * 0.05, 0, 1);
  const seq = S.demo.seq += 1;
  const audioBackend = 'off';

  let recheck = null;
  if (state === 'gated') {
    const cycleKey = `${sid}:${cycle}`;
    if (!S.demo.lastCycle.has(cycleKey) && local > 29) {
      S.demo.lastCycle.set(cycleKey, true);
      S.demo.round += 1;
      recheck = {
        p_fake: clamp(ema + 0.02, 0, 1),
        verdict: 'ai',
        backend: 'gend-8f',
        frames: 8,
        latency_ms: 1840,
        note: '8 帧窗口复核，只升级不降级。',
        round_id: S.demo.round,
      };
    }
  }

  return {
    type: 'frame',
    sid,
    seq,
    t: Date.now(),
    face: {
      p_fake: pFake,
      conf: 0.82,
      bbox: [96, 64, 192, 192],
      backend: 'plugin',
      latency_ms: 13.4,
      note: '',
      quality: {
        grade,
        name: gradeName,
        factor,
        face_px: grade === -1 ? 84 : 142,
        small_face: grade === -1,
        edge_density: grade === 2 ? 0.118 : grade === 1 ? 0.204 : 0.371,
        note: grade === 2 ? '边缘密度偏低，疑似磨皮/降噪' : '',
      },
      frame_idx: Math.round(elapsed * 11.7),
      seq_gap: seq % 97 === 0,
    },
    audio: {
      backend: audioBackend,
      p_fake: null,
      note: '音频模型未接入，仅上报链路指标',
      level_dbfs: -38 + Math.sin(elapsed * 1.3) * 6,
      peak: 0.62,
      clip_ratio: 0,
      flatness: 0.38,
      voice_ratio: 0.72,
      buffered_s: 2.0,
      ready: true,
    },
    fused: {
      state,
      level,
      ema,
      basis: recheck ? ['face', 'recheck'] : ['face'],
      single_modal: true,
      hits,
      need_hits: need,
      degraded: grade > 0 ? { grade, factor, name: gradeName } : undefined,
      evidence,
      note,
      recheck_escalated: !!recheck,
    },
    recheck,
    latency_ms: 12.4 + Math.sin(elapsed) * 1.6,
    model: 'demo-simulator',
  };
}

function tickDemo() {
  if (!S.demo.on) return;
  const elapsed = (performance.now() - S.demo.t0) / 1000;
  S.sessions.live = DEMO_SIDS.map((sid, i) => demoSummaryFor(sid, elapsed, i === 1 ? 'calm' : 'main'));
  if (!S.selectedSid) S.selectedSid = DEMO_SIDS[0];
  for (let i = 0; i < DEMO_SIDS.length; i += 1) {
    onFrame(demoFrameFor(i, elapsed));
  }
  S.health.uptime_s = 1832 + elapsed;
  S.health.sessions = DEMO_SIDS.length;
  renderStatus();
}

function seedDemoSeries() {
  const now = Date.now();
  DEMO_SIDS.forEach((sid, idx) => {
    const calm = idx === 1;
    const arr = [];
    for (let k = 0; k < 240; k += 1) {
      const x = k / 239;
      const base = calm
        ? 0.18 + 0.3 * Math.exp(-Math.pow((x - 0.42) / 0.14, 2)) + 0.018 * Math.sin(k / 5)
        : 0.14 + 0.62 * Math.exp(-Math.pow((x - 0.6) / 0.11, 2)) + 0.02 * Math.sin(k / 6);
      arr.push({
        t: now - 60000 + k * 250,
        ema: Math.round(clamp(base, 0, 1) * 1000) / 1000,
        pf: Math.round(clamp(base + Math.sin(k / 2.7) * 0.05, 0, 1) * 1000) / 1000,
      });
    }
    S.series.set(sid, arr);
  });
}

function startDemo() {
  stopDemo();
  cfg.demo = true;
  S.demo.on = true;
  S.demo.t0 = performance.now();
  S.demo.seq = 0;
  S.demo.round = 0;
  S.demo.lastCycle.clear();
  S.demo.ema.clear();
  S.health = demoHealthData();
  S.healthAt = Date.now();
  S.healthErr = null;
  S.healthFails = 0;
  S.healthMs = 1;
  S.modelInfo = demoModelData();
  S.modelAt = Date.now();
  S.modelErr = null;
  S.sessions = {
    live: DEMO_SIDS.map((sid, i) => demoSummaryFor(sid, 1, i === 1 ? 'calm' : 'main')),
    recent: demoRecentData(),
    at: Date.now(),
  };
  S.selectedSid = DEMO_SIDS[0];
  S.serverDemo = true;
  S.ws.state = 'idle';
  S.ws.degraded = false;
  S.ws.authError = false;
  S.ws.attempts = 0;
  S.frames.clear();
  S.frameGen.clear();
  S.series.clear();
  S.prevState.clear();
  S.lastRound.clear();
  S.lastRecheck.clear();
  S.bannersSig = '';
  S.ws.generation += 1;
  S.events = [];
  seedDemoSeries();
  pushEvent('info', '已切换到<b>本地演示数据</b>（非服务端结论）');
  tickDemo();
  S.demo.timer = setInterval(tickDemo, 250);
  syncDemoToggles();
  updateWatermark();
  renderAll();
  renderSystem();
}

function stopDemo() {
  if (S.demo.timer) clearInterval(S.demo.timer);
  S.demo.timer = null;
  S.demo.on = false;
}

function demoJumpTo(seconds) {
  if (!S.demo.on) return;
  S.demo.t0 = performance.now() - seconds * 1000;
  S.demo.ema.clear();
  tickDemo();
}


/* ==========================================================================
 * 03.5 · 防骗卫士（防骗知识智能体）
 *   - 本地知识库负责「查得到、查得准、可溯源」；云端模型只负责把片段说成人话
 *   - 每条回答：结论 → 动作 → 解释 → 出处（小字）→ 相关搜索
 *   - 相关搜索按钮只把问题填进输入框，不直接发送；回答里没有其它按钮/链接
 * ========================================================================== */
const QA = {
  ready: false,
  busy: false,
  hits: 0,
  health: null,
  hero: null,
  bound: false,
  history: [],
  mode: 'local',
  model: '',
  warned: false,
};

const QA_IP_SVG = [
  '<svg class="ip-svg" viewBox="0 0 64 74" aria-hidden="true" focusable="false">',
  '<ellipse class="ip-shadow" cx="32" cy="70" rx="15" ry="3" fill="rgba(16,24,40,.10)"/>',
  '<path class="ip-body" d="M17 46h30v12c0 7-6 11-15 13-9-2-15-6-15-13z" fill="#e8f6fb" stroke="#0A84FF" stroke-width="2" stroke-linejoin="round"/>',
  '<path d="M32 55l5 1.8v4.4c0 2.6-2.4 4.2-5 5-2.6-.8-5-2.4-5-5v-4.4z" fill="#37e0b1" opacity=".85"/>',
  '<path d="M14 50c-3 6-2 12 2 16l6-4z" fill="#0A84FF" opacity=".16"/>',
  '<path d="M50 50c3 6 2 12-2 16l-6-4z" fill="#0A84FF" opacity=".16"/>',
  '<circle cx="32" cy="31" r="17" fill="#ffffff" stroke="#0A84FF" stroke-width="2"/>',
  '<path d="M15 26c1.5-10 7.5-16 17-16s15.5 6 17 16z" fill="#0A84FF"/>',
  '<rect x="13" y="24" width="38" height="4.6" rx="2.3" fill="#0b1220"/>',
  '<circle cx="32" cy="15" r="3.4" fill="#f2c14e" stroke="#b8860b" stroke-width=".7"/>',
  '<path d="M32 11.6l.9 1.9 2.1.2-1.6 1.4.5 2.1-1.9-1-1.9 1 .5-2.1-1.6-1.4 2.1-.2z" fill="#fff8e1"/>',
  '<g class="ip-eyes">',
  '<circle cx="25.5" cy="32" r="2.5" fill="#0b1220"/><circle cx="38.5" cy="32" r="2.5" fill="#0b1220"/>',
  '<circle cx="26.2" cy="31.2" r=".8" fill="#fff"/><circle cx="39.2" cy="31.2" r=".8" fill="#fff"/>',
  '</g>',
  '<circle cx="21" cy="37" r="2.2" fill="#ffb3c1" opacity=".5"/>',
  '<circle cx="43" cy="37" r="2.2" fill="#ffb3c1" opacity=".5"/>',
  '<path d="M27 38.5c1.4 2 8.6 2 10 0" fill="none" stroke="#0b1220" stroke-width="1.6" stroke-linecap="round"/>',
  '<path d="M15 32a17 17 0 0 1 34 0" fill="none" stroke="#37e0b1" stroke-width="2" stroke-linecap="round" opacity=".9"/>',
  '<circle cx="15" cy="33" r="2.6" fill="#37e0b1"/><circle cx="49" cy="33" r="2.6" fill="#37e0b1"/>',
  '<circle class="ip-antenna" cx="48" cy="20" r="2.2" fill="#f2c14e"/>',
  '</svg>',
].join('');

function qaIp(className, thinking = false) {
  const node = el('span', `qa-ip ${className}`.trim());
  node.innerHTML = QA_IP_SVG;
  if (thinking) node.classList.add('is-thinking');
  return node;
}

function qaRenderIpHolders() {
  for (const node of $$('.qa-ip[data-ip]')) {
    if (!node.firstChild) node.innerHTML = QA_IP_SVG;
  }
}

function qaToken() {
  const token = (cfg.token || '').trim();
  return token || 'dev-token';
}

async function qaFetch(path, options = {}) {
  const method = options.method || 'GET';
  const timeout = options.timeout || 12000;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  const headers = { Accept: 'application/json', Authorization: `Bearer ${qaToken()}` };
  if (options.body !== undefined && options.body !== null) headers['Content-Type'] = 'application/json';
  try {
    const res = await fetch(urlJoin(path), {
      method,
      headers,
      body: options.body === undefined || options.body === null ? undefined : JSON.stringify(options.body),
      cache: 'no-store',
      signal: ctrl.signal,
    });
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const detail = data && (data.msg || (data.detail && data.detail.hint) || data.code);
      const err = new Error(detail || `HTTP ${res.status}`);
      err.status = res.status;
      err.code = data && data.code;
      throw err;
    }
    return data;
  } catch (err) {
    if (err && err.name === 'AbortError') {
      const timeoutErr = new Error(`请求超时（${Math.round(timeout / 1000)} 秒）`);
      timeoutErr.status = 0;
      throw timeoutErr;
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function qaSetState(state, text, badgeText) {
  const pill = $('#qaDataPill');
  if (pill) pill.dataset.state = state === 'live' ? 'live' : 'off';
  setText($('#qaDataText'), text || (state === 'live' ? '已接入 · 防骗卫士' : '未接入'));
  const portBadge = $('#qaPortBadge');
  if (portBadge) {
    portBadge.className = `badge ${state === 'live' ? 'badge-safe' : 'badge-danger'}`;
    portBadge.textContent = badgeText || (state === 'live' ? '已接入' : '未接入');
  }
  const send = $('#qaSendBtn');
  if (send) send.disabled = state !== 'live';
}

function qaShortReason(text) {
  const s = String(text || '');
  if (/未开通|ModelNotOpen|InvalidEndpointOrModel/i.test(s)) return '模型未开通';
  if (/arrearage|欠费|overdue/i.test(s)) return '账户欠费';
  if (/超时|timed out|timeout/i.test(s)) return '接口超时';
  if (/鉴权|401|403/i.test(s)) return '鉴权失败';
  if (/不可达|URLError|unreachable/i.test(s)) return '接口不可达';
  return s.length > 24 ? s.slice(0, 24) + '…' : s;
}

function qaRenderAgentMode(agent, llmInfo) {
  const info = agent || {};
  QA.mode = info.mode === 'llm' ? 'llm' : 'local';
  QA.model = info.model || '';
  const err = llmInfo && llmInfo.last_error;
  const modeBadge = $('#qaModeBadge');
  if (modeBadge) {
    modeBadge.textContent = QA.mode === 'llm' ? '云端思考' : '本地检索';
    modeBadge.classList.toggle('is-local', QA.mode !== 'llm');
    modeBadge.title = QA.mode === 'llm'
      ? `云端思考模型：${QA.model || 'Qwen'}；问题文本与检索片段会发送给云端模型，音视频始终不出本机`
      : (err ? `云端模型不可用：${qaShortReason(err)}；已自动切换本地检索` : '全本地检索，问题不出本机');
  }
  const privacy = $('#qaPrivacy');
  if (privacy) {
    if (err && QA.mode !== 'llm') {
      privacy.textContent = `本地检索 · 云端模型不可用（${qaShortReason(err)}），已自动回退`;
    } else if (QA.mode === 'llm') {
      privacy.textContent = `云端思考 · 问题文本与知识片段出本机 · ${QA.model || 'Qwen'}`;
    } else {
      privacy.textContent = '本地检索 · 问题不出本机';
    }
  }
  if (err && QA.mode !== 'llm' && !QA.warned) {
    QA.warned = true;
    toast(`防骗卫士的云端模型不可用（${qaShortReason(err)}），已切换本地检索`, 'warn', 6200);
  }
  const sideState = $('#qaSideState');
  if (sideState) sideState.textContent = '本地知识库';
}

function qaRenderMeta(health) {
  const counts = (health && health.counts) || {};
  setText($('#qaKbVersion'), `KB ${health && health.kb_version ? health.kb_version : '—'}`);
  const stats = $('#qaStats');
  if (stats) {
    stats.replaceChildren();
    // kb.json 只收知识卡，没有法条数组也没有测评题数组（2号 2026-12-09 13:45 口径）。
    // 这两格给 0 会被读成"收录了但解析失败"，所以恒显示「—」并挂说明。
    const rows = [
      [counts.cards, '知识卡', ''],
      ['—', '法规原文', '知识库暂未收录'],
      ['—', '评测题', '知识库暂未收录'],
    ];
    for (const [value, label, tip] of rows) {
      const cell = el('div', 'qa-stat');
      cell.append(el('b', '', value === undefined || value === null ? '—' : String(value)), el('span', '', label));
      if (tip) cell.title = tip;
      stats.append(cell);
    }
  }
  const layers = $('#qaLayers');
  if (layers) {
    layers.replaceChildren();
    const items = (health && health.layers) || [];
    const max = items.reduce((m, it) => Math.max(m, Number(it.count) || 0), 1);
    for (const item of items) {
      const row = el('div', 'qa-layer');
      const name = el('span', 'qa-layer-name', `${item.layer} ${item.name || ''}`.trim());
      name.title = `${item.layer} ${item.name || ''}`.trim();
      const bar = el('span', 'bar');
      const fill = el('i');
      fill.style.width = `${Math.max(4, Math.round((Number(item.count) || 0) / max * 100))}%`;
      bar.append(fill);
      row.append(name, bar, el('b', '', String(item.count ?? '—')));
      layers.append(row);
    }
  }
  qaRenderAgentMode(health && health.agent, health && health.llm);
}

function qaChip(question, layer) {
  const chip = el('button', 'qa-chip');
  chip.type = 'button';
  chip.dataset.q = question;
  if (layer) chip.append(el('span', 'qa-chip-layer', layer));
  chip.append(el('span', '', question));
  return chip;
}

let qaSugExpanded = false;   // 左右两侧共用同一个展开状态，点哪边都一起开

function qaRenderSuggestions(items) {
  const HERO_SHOW = 4;
  const HOT_SHOW = 5;
  const toggle = (box, cls) => {
    if (items.length <= HOT_SHOW) return;
    const more = el('button', cls, qaSugExpanded ? '收起' : `展开全部 ${items.length} 条`);
    more.type = 'button';
    more.addEventListener('click', () => {
      qaSugExpanded = !qaSugExpanded;
      qaRenderSuggestions(items);
    });
    box.append(more);
  };

  const heroBox = $('#qaSuggest');
  if (heroBox) {
    heroBox.replaceChildren();
    const shown = qaSugExpanded ? items : items.slice(0, HERO_SHOW);
    for (const item of shown) heroBox.append(qaChip(item.question, item.layer));
    if (items.length > HERO_SHOW) toggle(heroBox, 'qa-chip qa-chip-more');
  }

  const hotBox = $('#qaHot');
  if (hotBox) {
    // 收起时只画 5 条：右栏还要放知识库概览，铺满会把整块顶出可视区
    hotBox.replaceChildren();
    const shown = qaSugExpanded ? items : items.slice(0, HOT_SHOW);
    for (const item of shown) hotBox.append(qaChip(item.question, item.layer));
  }
}

function qaSideError(err) {
  const reason = qaErrorText(err);
  const heroBox = $('#qaSuggest');
  if (heroBox) heroBox.replaceChildren(el('span', 'qa-chip qa-chip-loading', '防骗卫士未接入，先检查「连接设置」里的令牌'));
  const stats = $('#qaStats');
  if (stats) {
    stats.replaceChildren();
    stats.append(el('div', 'qa-side-empty', `未读到知识库：${reason}`));
  }
  const layers = $('#qaLayers');
  if (layers) layers.replaceChildren();
  const hot = $('#qaHot');
  if (hot) {
    hot.replaceChildren();
    hot.append(el('div', 'qa-side-empty', '知识库未接入，常问入口不可用。'));
    const retry = el('button', 'btn btn-ghost btn-sm', '重新连接');
    retry.type = 'button';
    retry.addEventListener('click', () => qaInit());
    hot.append(retry);
  }
  const sideState = $('#qaSideState');
  if (sideState) {
    sideState.className = 'badge badge-danger';
    sideState.textContent = '未连接';
  }
  const modeBadge = $('#qaModeBadge');
  if (modeBadge) {
    modeBadge.textContent = '未连接';
    modeBadge.classList.add('is-local');
  }
}

function qaErrorText(err) {
  if (!err) return '未知错误';
  if (err.status === 401) return '令牌错误：请在「连接设置」里填 dev-token（或与后端一致的令牌）';
  if (err.status === 503) return '知识库未就绪：程序/kb 目录缺失或损坏';
  if (err.status === 400) return err.message || '问题不合法';
  if (err.status === 0) return err.message || '后端未启动或网络不可达';
  return err.message || `HTTP ${err.status}`;
}

function qaScroll(alignNode) {
  const log = $('#qaLog');
  if (!log) return;
  requestAnimationFrame(() => {
    if (alignNode && alignNode.isConnected && log.scrollHeight > log.clientHeight) {
      const delta = alignNode.offsetTop - log.offsetTop - 6;
      if (delta > 0 && delta < log.scrollHeight) {
        log.scrollTop = delta;
        return;
      }
    }
    log.scrollTop = log.scrollHeight;
  });
}

function qaAppend(node, align = 'bottom') {
  const log = $('#qaLog');
  if (!log) return;
  log.append(node);
  qaScroll(align === 'top' ? node : null);
}

function qaFill(question) {
  const input = $('#qaInput');
  if (!input) return;
  input.value = String(question || '');
  qaAutoGrow(input);
  input.focus();
  toast('已填入输入框，按 Enter 发送', 'info', 2200);
}

function qaUserNode(question) {
  const wrap = el('div', 'qa-msg qa-msg-user');
  wrap.append(el('div', 'qa-bubble', question));
  return wrap;
}

function qaMsgHead(metaText, badgeNode, thinking = false) {
  const head = el('div', 'qa-msg-head');
  head.append(qaIp('qa-ip-msg', thinking));
  const who = el('div', 'qa-who');
  who.append(el('strong', '', '防骗卫士'), el('span', '', metaText || '正在连接知识库'));
  head.append(who);
  if (badgeNode) head.append(badgeNode);
  return head;
}

function qaThinkingNode() {
  const wrap = el('div', 'qa-msg qa-msg-bot');
  wrap.append(qaMsgHead('正在快速思考…', badge('思考中', 'badge-info'), true));
  const bubble = el('div', 'qa-bubble qa-thinking');
  bubble.append(el('div', 'qa-think-title', '防骗卫士正在思考'));
  const steps = el('div', 'qa-think-steps');
  for (const label of ['理解问题', '检索知识库', '核对法条出处']) {
    steps.append(el('span', 'qa-think-step', label));
  }
  bubble.append(steps);
  wrap.append(bubble);
  return wrap;
}

function qaStatusBadge(payload) {
  const flags = (payload && payload.risk_flags) || [];
  if (flags.includes('refusal')) return badge('拒答', 'badge-warning', '该问题超出知识库回答边界');
  if (flags.includes('not_found')) return badge('未命中', 'badge-danger', '没有检索到可靠依据');
  const conf = Number(payload && payload.confidence);
  if (Number.isFinite(conf) && conf >= 0.75) return badge('高置信', 'badge-safe', `置信度 ${conf.toFixed(2)}`);
  return badge('参考', 'badge-info', Number.isFinite(conf) ? `置信度 ${conf.toFixed(2)}` : '');
}

function qaMetaLine(payload) {
  const topic = payload && payload.topic;
  const conf = Number(payload && payload.confidence);
  const confText = Number.isFinite(conf) ? ` · 置信度 ${conf.toFixed(2)}` : '';
  const modeText = (payload && payload.agent && payload.agent.mode === 'llm')
    ? ` · ${payload.agent.model || '云端'}`
    : ' · 本地';
  if (topic) return `${topic.id} · ${topic.layer} ${topic.layer_name || ''}${confText}${modeText}`;
  const flags = (payload && payload.risk_flags) || [];
  if (flags.includes('refusal')) return `拒答 · 边界说明${confText}`;
  return `未命中知识卡${confText}${modeText}`;
}

function qaEmergencyNode(emergency) {
  const box = el('div', 'qa-emergency');
  const head = el('div', 'qa-emergency-hd');
  const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  icon.setAttribute('class', 'ico');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#i-alert');
  icon.append(use);
  head.append(icon, el('strong', '', emergency.title || '紧急处置'));
  box.append(head);
  if (emergency.note) box.append(el('p', '', emergency.note));
  if (Array.isArray(emergency.steps) && emergency.steps.length) {
    const steps = el('ol', 'qa-steps');
    for (const step of emergency.steps) steps.append(el('li', '', step));
    box.append(steps);
  }
  if (emergency.source) box.append(el('span', 'qa-emergency-src', `处置步骤来源：${emergency.source}`));
  return box;
}

function qaStepsNode(steps) {
  if (!Array.isArray(steps) || !steps.length) return null;
  const list = el('ol', 'qa-steps');
  for (const step of steps) list.append(el('li', '', step));
  return list;
}

function qaBodyNode(bodyText) {
  const text = String(bodyText || '').trim();
  if (!text) return null;
  const body = el('div', 'qa-body');
  for (const line of text.split(/\n+/)) {
    const lineText = line.trim();
    if (lineText) body.append(el('p', '', lineText));
  }
  return body;
}

function qaSourcesNode(sources) {
  const box = el('div', 'qa-src');
  box.append(el('span', 'qa-src-label', '出处'));
  const list = (Array.isArray(sources) && sources.length ? sources : ['DualGuard 防骗知识库'])
    .map((item) => String(item || '').trim())
    .filter(Boolean);
  box.append(el('span', 'qa-src-text', list.join('；')));
  return box;
}

function qaSearchesNode(queries) {
  if (!Array.isArray(queries) || !queries.length) return null;
  const box = el('div', 'qa-searches');
  box.append(el('span', 'qa-searches-label', '相关搜索'));
  for (const query of queries) {
    const chip = el('button', 'qa-search-chip', String(query));
    chip.type = 'button';
    chip.title = '填入输入框';
    chip.addEventListener('click', () => qaFill(query));
    box.append(chip);
  }
  return box;
}

function qaAnswerNode(payload) {
  const wrap = el('div', 'qa-msg qa-msg-bot');
  wrap.append(qaMsgHead(qaMetaLine(payload), qaStatusBadge(payload)));

  const bubble = el('div', 'qa-bubble');

  const thinkMs = Number(payload.thinking_ms || payload.latency_ms || 0);
  if (thinkMs > 0) {
    const mode = payload.agent && payload.agent.mode === 'llm'
      ? `云端 ${payload.agent.model || 'Qwen'}`
      : '本地检索';
    bubble.append(el('div', 'qa-think-line', `已思考 ${thinkMs} ms · ${mode} · 引用 ${(payload.sources || []).length} 条`));
  }

  if (payload.emergency) bubble.append(qaEmergencyNode(payload.emergency));
  if (payload.notice) bubble.append(el('div', 'qa-notice', payload.notice));
  if (payload.answer_short) bubble.append(el('p', 'qa-lead', payload.answer_short));

  const duplicateSteps = payload.emergency && payload.topic
    && payload.emergency.card_id === payload.topic.id;
  if (!duplicateSteps) {
    const steps = qaStepsNode(payload.steps);
    if (steps) bubble.append(steps);
  }

  const body = qaBodyNode(payload.answer_body);
  if (body) bubble.append(body);

  // 所有回答（含拒答/未命中）都必须带出处小字
  bubble.append(qaSourcesNode(payload.sources));

  // 回答内唯一的交互：相关搜索（只填充输入框）
  const searches = qaSearchesNode(payload.related_queries);
  if (searches) bubble.append(searches);

  const foot = el('div', 'qa-foot');
  const kbVersion = payload.kb_version ? `KB ${payload.kb_version}` : 'KB —';
  const latency = Number.isFinite(Number(payload.latency_ms)) ? `${payload.latency_ms} ms` : '—';
  foot.append(el('span', '', `${kbVersion} · ${latency}`));
  if (payload.disclaimer) foot.append(el('span', '', payload.disclaimer));
  bubble.append(foot);

  wrap.append(bubble);
  return wrap;
}

function qaErrorNode(question, err) {
  const wrap = el('div', 'qa-msg qa-msg-bot');
  wrap.append(qaMsgHead('连接失败', badge('错误', 'badge-danger')));
  const bubble = el('div', 'qa-bubble qa-error');
  bubble.append(el('strong', '', '防骗卫士没能拿到答案'), el('p', '', qaErrorText(err)));
  const bar = el('div', 'qa-actions');
  const retry = el('button', 'btn btn-sm btn-primary', '重试');
  retry.type = 'button';
  retry.addEventListener('click', () => qaSend(question));
  bar.append(retry);
  bubble.append(bar);
  bubble.append(el('div', 'qa-foot', '这次没有渲染任何兜底答案；知识库与出处仍以本地为准。'));
  wrap.append(bubble);
  return wrap;
}

function qaAutoGrow(textarea) {
  if (!textarea) return;
  textarea.style.height = 'auto';
  textarea.style.height = `${Math.min(120, Math.max(22, textarea.scrollHeight))}px`;
}

function qaClear() {
  const log = $('#qaLog');
  if (!log) return;
  log.replaceChildren();
  log.classList.remove('is-chat');
  if (QA.hero) log.append(QA.hero);
  log.dataset.filled = 'false';
  QA.hits = 0;
  QA.history = [];
  const input = $('#qaInput');
  if (input) {
    input.value = '';
    qaAutoGrow(input);
    input.focus();
  }
}

async function qaSend(text) {
  if (QA.busy) return;
  const input = $('#qaInput');
  const question = String(text !== undefined ? text : (input ? input.value : '')).trim();
  if (!question) {
    toast('请先输入一个防骗问题', 'info', 2400);
    if (input) input.focus();
    return;
  }
  if (!QA.ready) {
    toast('防骗卫士未接入：先看右侧「知识库概览」的报错，或到「连接设置」检查令牌', 'danger', 5600);
    return;
  }
  if (input) {
    input.value = '';
    qaAutoGrow(input);
  }
  if (QA.hero && QA.hero.isConnected) QA.hero.remove();
  const qaLog = $('#qaLog');
  if (qaLog) qaLog.classList.add('is-chat');

  const userNode = qaUserNode(question);
  qaAppend(userNode);
  const loading = qaThinkingNode();
  qaAppend(loading);

  QA.busy = true;
  const sendBtn = $('#qaSendBtn');
  if (sendBtn) sendBtn.disabled = true;
  const portBadge = $('#qaPortBadge');
  if (portBadge) {
    portBadge.className = 'badge badge-info';
    portBadge.textContent = '思考中';
  }

  const history = QA.history.slice(-6);

  try {
    const [payload] = await Promise.all([
      qaFetch('/api/qa/agent', { method: 'POST', body: { question, history }, timeout: 15000 }),
      new Promise((resolve) => setTimeout(resolve, 520)),
    ]);
    loading.remove();
    QA.hits += 1;
    const log = $('#qaLog');
    if (log) log.dataset.filled = 'true';
    qaAppend(qaAnswerNode(payload));
    if (payload.agent) qaRenderAgentMode(payload.agent, payload.agent.llm || null);
    if (userNode) qaScroll(userNode);

    QA.history.push({ role: 'user', content: question });
    QA.history.push({
      role: 'assistant',
      content: `${payload.answer_short || ''} ${String(payload.answer_body || '').slice(0, 160)}`,
    });
    QA.history = QA.history.slice(-8);

    const flags = (payload && payload.risk_flags) || [];
    if (!flags.includes('refusal') && !flags.includes('not_found')
        && Number(payload && payload.confidence) < 0.45) {
      toast('这条没有高置信度依据，建议同时拨打 96110 核实', 'warn', 5000);
    }
  } catch (err) {
    loading.remove();
    qaAppend(qaErrorNode(question, err));
    toast(`防骗卫士回答失败：${qaErrorText(err)}`, 'danger', 5600);
    if (err && err.status === 401) {
      QA.ready = false;
      qaSetState('off', '令牌错误', '令牌错误');
    }
  } finally {
    QA.busy = false;
    if (sendBtn) sendBtn.disabled = !QA.ready;
    if (portBadge) {
      portBadge.className = `badge ${QA.ready ? 'badge-safe' : 'badge-danger'}`;
      portBadge.textContent = QA.ready ? '已接入' : '未接入';
    }
  }
}

async function qaLoadSide() {
  let suggestions = null;
  try {
    suggestions = await qaFetch('/api/qa/suggestions?limit=10', { timeout: 5000 });
  } catch {
    suggestions = null;
  }

  const heroBox = $('#qaSuggest');
  if (suggestions && suggestions.items) {
    qaRenderSuggestions(suggestions.items);
  } else {
    if (heroBox) heroBox.replaceChildren(el('span', 'qa-chip qa-chip-loading', '常问问题加载失败'));
    const hot = $('#qaHot');
    if (hot) hot.replaceChildren(el('div', 'qa-side-empty', '常问入口加载失败，可直接在左侧输入问题。'));
  }
}

function qaBind() {
  if (QA.bound) return;
  QA.bound = true;
  $('#qaSendBtn')?.addEventListener('click', () => qaSend());
  $('#qaClearBtn')?.addEventListener('click', qaClear);
  const input = $('#qaInput');
  input?.addEventListener('input', () => qaAutoGrow(input));
  input?.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    if (event.shiftKey) return;
    if (event.isComposing) return;
    event.preventDefault();
    qaSend();
  });
  for (const selector of ['#qaSuggest', '#qaHot']) {
    $(selector)?.addEventListener('click', (event) => {
      const chip = event.target.closest('.qa-chip[data-q]');
      if (chip) qaFill(chip.dataset.q);
    });
  }
}

async function qaInit() {
  QA.hero = $('#qaHero');
  qaRenderIpHolders();
  qaBind();
  qaSetState('off', '连接中…', '连接中');
  try {
    const health = await qaFetch('/api/qa/health', { timeout: 6000 });
    if (!health || !health.ok) throw new Error((health && (health.msg || health.code)) || '知识库未就绪');
    QA.ready = true;
    QA.retry = 0;                 // 连上了就把冷启动重试计数清掉
    QA.health = health;
    qaSetState('live', `已接入 · KB ${health.kb_version || ''}`, '已接入');
    qaRenderMeta(health);
    await qaLoadSide();
    let preset = '';
    try { preset = new URLSearchParams(location.search).get('qa') || ''; } catch { preset = ''; }
    if (preset.trim()) {
      if (location.hash !== '#/qa') location.hash = '#/qa';
      qaSend(preset.trim());
    }
  } catch (err) {
    QA.ready = false;
    const qaAuthBad = err.status === 401;
    qaSetState('off', qaAuthBad ? '令牌错误' : '未接入', qaAuthBad ? '令牌错误' : '未接入');
    qaSideError(err);
    // 冷启动自愈：壳 t+1s 就出窗口，服务端 t+8~10s 才 LISTEN，这一枪必然
    // Failed to fetch / ERR_CONNECTION_REFUSED（12-11 现场「防骗卫士连不上」）。
    // 每 2 秒重试，最多 30 次（约 1 分钟），连上以后自动变「已接入」。
    if (!qaAuthBad) {
      QA.retry = (QA.retry || 0) + 1;
      if (QA.retry <= 30) {
        clearTimeout(QA.retryTimer);
        QA.retryTimer = setTimeout(function () { qaInit(); }, 2000);
        return;
      }
    }
  }
}

/* ==========================================================================
 * 04 · 路由 / 事件绑定 / 启动
 * ========================================================================== */

const ROUTES = {
  live: '实时监控',
  history: '历史回看',
  system: '系统信息',
  stats: '检测统计数据',
  qa: '防骗知识问答',
};

/* 活体核验不再是一级页面：旧的 #/liveness 直接回落到实时监控 */
const ROUTE_ALIASES = { liveness: 'live' };

function setRoute(route, updateHash = false) {
  if (!ROUTES[route]) route = 'live';
  // 切换页面不停止实时监测：预览/检测在后台继续跑，回来时画面还在
  S.route = route;
  document.body.classList.toggle('qa-full', route === 'qa');
  {
    /* [monitor-live] 另外三个页面的 section 由外壳导航管理，这里只管 #monLive 里的那个 */
    const _live = document.getElementById('monLive');
    const _views = _live ? Array.from(_live.querySelectorAll('.view')) : [];
    for (const view of _views) view.hidden = view.id !== `view-${route}`;
  }
  for (const item of $$('.nav-item[data-route]')) {
    item.classList.toggle('is-active', item.dataset.route === route);
  }
  setText($('#pageName'), ROUTES[route]);
  /* 外壳标题由外壳自己管 */
  /* 外壳不用 hash 路由 */
  if (route === 'history') renderHistory();
  if (route === 'system') {
    renderSystem();
    if (!S.selfcheck.at && !S.selfcheck.running && !cfg.demo && S.health?.ok) {
      window.setTimeout(() => {
        if (S.route === 'system' && !S.selfcheck.at && !S.selfcheck.running) runSelfCheck();
      }, 260);
    }
  }
  if (route === 'live') {
    renderLive();
    requestAnimationFrame(() => renderChart());
  }
}

function routeFromHash() {
  const hash = (location.hash || '').replace(/^#\/?/, '').trim();
  const target = ROUTE_ALIASES[hash] || hash || 'live';
  setRoute(target, target !== hash);
}

function updateClock() {
  const now = new Date();
  setText($('#clockTime'), `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}:${String(now.getSeconds()).padStart(2, '0')}`);
  setText($('#clockDate'), fmtDay(now.getTime()));
}

function toggleFullscreen() {
  if (!document.fullscreenElement) {
    document.documentElement.requestFullscreen?.().catch((err) => toast(`无法进入全屏：${err.message}`, 'warn'));
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
}

function runBannerAction(action) {
  switch (action) {
    case 'settings': openSettings(); break;
    case 'demo-off': setDemo(false); break;
    case 'retry-ws':
      S.ws.authError = false;
      S.ws.degraded = false;
      S.ws.attempts = 0;
      connectWS();
      toast('正在重连只读结果流…', 'info', 2400);
      break;
    case 'refresh': refreshAll(); break;
    case 'refresh-model': refreshModelInfo(true); break;
    case 'system': location.hash = '#/system'; break;
    default: break;
  }
}

function bindEvents() {
  // 实时画面（本地采集预览）
  bindStream();
  // 顶部操作
  $('#btnRefresh')?.addEventListener('click', async () => {
    if (cfg.demo) {
      toast('当前是本地演示数据，实时流与轮询均已暂停', 'info', 2600);
      return;
    }
    const btn = $('#btnRefresh');
    if (btn) btn.disabled = true;
    toast('正在刷新 REST 数据…', 'info', 1800);
    try { await refreshAll(); } finally { if (btn) btn.disabled = false; }
    toast('已刷新', 'ok', 1800);
  });
  $('#btnDebug')?.addEventListener('click', () => {
    openDrawer('#debugDrawer');
    switchDebugTab(S.debugTab);
  });
  $('#btnFullscreen')?.addEventListener('click', toggleFullscreen);
  for (const sel of ['#btnSettings', '#btnSettingsTop', '#btnFootSettings']) {
    $(sel)?.addEventListener('click', openSettings);
  }

  // 演示开关
  $('#demoToggle')?.addEventListener('change', (e) => setDemo(e.target.checked));

  // 侧栏/顶部导航（锚点自身会改 hash，这里只处理点击时视图切换的即时性）
  for (const item of $$('.nav-item[data-route]')) {
    item.addEventListener('click', (e) => {
      e.preventDefault();
      const route = item.dataset.route;
      if (S.route !== route) setRoute(route, true);
    });
  }

  // 横幅动作
  $('#bannerStack')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action]');
    if (btn) runBannerAction(btn.dataset.action);
  });

  // 会话选择
  $('#liveSessionList')?.addEventListener('click', (e) => {
    const item = e.target.closest('.sess');
    if (item?.dataset.sid) selectSid(item.dataset.sid);
  });
  $('#recentSessionList')?.addEventListener('click', (e) => {
    const item = e.target.closest('.sess');
    if (item?.dataset.sid) selectSid(item.dataset.sid);
  });
  $('#btnGotoHistory')?.addEventListener('click', () => { location.hash = '#/history'; });
  $('#btnClearSid')?.addEventListener('click', async () => {
    cfg.sid = '';
    saveCfg();
    toast('已取消 sid 过滤，重新订阅全部会话', 'info');
    await restartApp();
  });
  $('#btnHistoryRefresh')?.addEventListener('click', async () => {
    await refreshSessions();
    renderHistory();
    toast(cfg.demo ? '演示数据已刷新' : '历史会话已刷新', 'ok', 1800);
  });

  // ---------------------------------------------------------------
  // 历史识别结果导出（主人 12-13 派；2号 14:32 转的具体要求）
  //   内容两样：①触发警告的那句话（时间 + 文案 + 分数 + 直判/周期）
  //            ②历史识别结果逐条（时间 / 状态 / 等级 / 文案）
  //   产物一个 txt（UTF-8 带 BOM，记事本直接看）。
  //   数据源：/api/pet/history（桌宠识别事件的存根，需要 X-API-Key）
  // ---------------------------------------------------------------
  const EXPORT_STATUS_CN = {
    alert: '告警', thinking: '送鉴真', listening: '在听', idle: '待机', educate: '科普', error: '异常',
  };
  const EXPORT_LEVEL_CN = { info: '提示', warn: '可疑', danger: '高危' };

  async function petHistoryRaw(n = 200) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 12000);
    try {
      const headers = { Accept: 'application/json' };
      if (cfg.token) headers['X-API-Key'] = cfg.token;
      const res = await fetch(urlJoin(`/api/pet/history?n=${n}`), { signal: ctrl.signal, cache: 'no-store', headers });
      if (res.status === 401 || res.status === 403) {
        throw new Error('读不到识别历史：令牌不对或没填。到「连接设置」里填上服务令牌再导。');
      }
      if (!res.ok) throw new Error(`读不到识别历史：HTTP ${res.status}`);
      const data = await res.json();
      const items = Array.isArray(data?.items) ? data.items : [];
      // 1号 12-13 15:54 起多回三个键：cap / dropped / total。
      // 老版本后端没有这三个键 —— 一律当「不知道」，不要凭空说"这是全部"。
      const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
      return {
        items,
        cap: num(data?.cap),
        dropped: num(data?.dropped) ?? (Array.isArray(data?.items) ? 0 : null),
        total: num(data?.total),
      };
    } finally {
      clearTimeout(timer);
    }
  }

  function expTs(v) {
    const t = typeof v === 'number' ? v * 1000 : Date.parse(String(v || ''));
    if (!Number.isFinite(t)) return '—';
    const d = new Date(t);
    const p = (n) => (n < 10 ? `0${n}` : `${n}`);
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  // 分数可能藏在几个地方，取到第一个数字就用；都没有就返回 { v: null, axis: '' }。
  // 1号 提醒：音频轴的 voice_p 和视频轴的 p_fake 混在一列，读者分不清 —— 带上轴标。
  function expScore(it) {
    const e = (it && it.evidence) || {};
    const cand = [
      [e.voice_p, '声'],
      [e.p_fake, '画'],
      [e.p, ''],
      [e.score, ''],
      [it.p, ''],
      [it.score, ''],
    ];
    for (const [c, axis] of cand) {
      if (typeof c === 'number' && Number.isFinite(c)) return { v: c, axis };
    }
    return { v: null, axis: '' };
  }

  function expScoreText(it) {
    const s = expScore(it);
    return s.v === null ? '—' : `p=${s.v.toFixed(2)}${s.axis ? `(${s.axis})` : ''}`;
  }

  // ASR 原文：后端目前不保证存；能拿到就写，拿不到就明说「后端没存」，不编
  function expAsr(it) {
    const e = (it && it.evidence) || {};
    const v = e.asr || e.asr_text || e.text || it.asr || it.asr_text;
    return typeof v === 'string' && v.trim() ? v.trim() : '';
  }

  function expDirect(it) {
    if (it && it.direct === true) return '直判';
    if (it && it.direct === false) return '周期';
    return '—';
  }

  function buildHistoryTxt(items, meta) {
    const M = meta || {};
    const now = new Date();
    const pad = (n) => (n < 10 ? `0${n}` : `${n}`);
    const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    const L = [];
    L.push('双模鉴真系统 · 历史识别结果');
    L.push(`导出时间：${stamp}`);
    const head = M.total !== null && M.total !== undefined
      ? `本文件 ${items.length} 条，这段会话累计识别 ${M.total} 条`
      : `本文件 ${items.length} 条`;
    L.push(`数据来源：GET /api/pet/history?n=200（桌宠识别存根；${head}）`);
    // 1号 15:54：缓存满了会挤掉最老的，不提示的话「共 N 条」就是假的
    if (M.dropped > 0) {
      L.push(`注意：更早的 ${M.dropped} 条记录已被缓存挤掉，本文件只含最近 ${items.length} 条${M.cap ? `（缓存上限 ${M.cap}）` : ''}。`);
    }
    L.push('说明：结论由服务端给出，本文件只做汇总；ASR 原文若后端未入库，行内写「（后端未存 ASR 原文）」。');
    L.push('');
    L.push('一、触发警告的那句话');
    // 倒序找最近一条告警
    const alerts = items.filter((it) => String(it && it.status) === 'alert' || String(it && it.message_level) === 'danger');
    // 「哪句话触发了警告」——只有在后端存了 ASR 原文时才算"那句话"。
    // 优先取最近一条**带原文**的告警；都没有原文再退回最近一条告警。
    const newest = alerts[alerts.length - 1];
    const withAsr = alerts.filter((it) => expAsr(it));
    const last = withAsr.length ? withAsr[withAsr.length - 1] : newest;
    if (!last) {
      L.push('（这段时间没有触发过告警）');
    } else {
      L.push(`时间：${expTs(last.received_at ?? last.ts)}`);
      L.push(`状态 / 等级：${EXPORT_STATUS_CN[last.status] || last.status || '—'} · ${EXPORT_LEVEL_CN[last.message_level] || last.message_level || '—'}（${last.message_level || '—'}）`);
      L.push(`结论：${String(last.message || '').trim() || '—'}`);
      L.push(`分数：${expScoreText(last)}`);
      L.push(`判定来源：${expDirect(last)}${last.silent ? '（低于所选级别，仅留痕）' : ''}`);
      L.push(`ASR 原文：${expAsr(last) || '（后端未存 ASR 原文）'}`);
      if (newest && last !== newest) {
        L.push(`注意：最近一条告警在 ${expTs(newest.received_at ?? newest.ts)}，但它没有 ASR 原文；上面这条是最近一条带原文的。`);
      }
      if (alerts.length > 1) {
        L.push(`（这段时间共 ${alerts.length} 条告警，逐条见下一节）`);
      }
    }
    L.push('');
    L.push(`二、历史识别结果（逐条，共 ${items.length} 条）`);
    if (!items.length) {
      L.push('（还没有任何识别记录）');
    } else {
      items.forEach((it, i) => {
        const parts = [
          `${String(i + 1).padStart(2, ' ')}.`,
          expTs(it.received_at ?? it.ts),
          `${EXPORT_STATUS_CN[it.status] || it.status || '—'}(${it.status || '—'})`,
          EXPORT_LEVEL_CN[it.message_level] || it.message_level || '—',
          expDirect(it),
          expScoreText(it),
          String(it.message || '').trim() || '—',
        ];
        if (it.silent) parts.push('（仅留痕）');
        L.push(parts.join('  '));
      });
    }
    L.push('');
    L.push('—— 本文件由「实时鉴真监控 · 历史回看 → 导出 txt」生成，内容与页面同源，不含任何上行数据。');
    return L.join('\r\n');
  }

  function downloadTxt(name, text) {
    // UTF-8 BOM：记事本双击就直接是中文，不会变成乱码
    const blob = new Blob([`\ufeff${text}`], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }

  $('#btnHistoryExport')?.addEventListener('click', async () => {
    const btn = $('#btnHistoryExport');
    if (btn?.disabled) return;
    if (btn) btn.disabled = true;
    try {
      const got = await petHistoryRaw(200);
      const items = got.items || [];
      const now = new Date();
      const pad = (n) => (n < 10 ? `0${n}` : `${n}`);
      const name = `DualGuard-历史识别-${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}.txt`;
      downloadTxt(name, buildHistoryTxt(items, got));
      toast(items.length ? `已导出 ${items.length} 条识别记录` : '已导出（这段时间还没有识别记录）', 'ok', 2600);
    } catch (err) {
      toast(err?.message || '导出失败', 'bad', 5200);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $('#historyBody')?.addEventListener('click', (e) => {
    const row = e.target.closest('tr[data-sid]');
    if (row?.dataset.sid) openSessionDrawer(row.dataset.sid);
  });
  $('#btnClearEvents')?.addEventListener('click', () => {
    S.events = [];
    renderEvents();
  });
  $('#btnToggleEvents')?.addEventListener('click', () => {
    S.eventsExpanded = !S.eventsExpanded;
    renderEvents();
  });

  // 曲线悬停
  const canvas = $('#trendCanvas');
  const wrap = $('#chartWrap');
  canvas?.addEventListener('mousemove', (e) => {
    const rect = canvas.getBoundingClientRect();
    S.chart.hoverX = e.clientX - rect.left;
    scheduleChart();
  });
  canvas?.addEventListener('mouseleave', () => {
    S.chart.hoverX = null;
    const tip = $('#chartTip');
    if (tip) tip.hidden = true;
    drawChart();
  });
  wrap?.addEventListener('mouseleave', () => {
    S.chart.hoverX = null;
    const tip = $('#chartTip');
    if (tip) tip.hidden = true;
    drawChart();
  });

  // 自检
  $('#btnSelfCheck')?.addEventListener('click', runSelfCheck);

  // 设置抽屉
  $('#btnSaveCfg')?.addEventListener('click', saveSettings);
  $('#btnTestCfg')?.addEventListener('click', testSettings);
  $('#btnResetCfg')?.addEventListener('click', resetSettings);

  // 调试
  for (const tab of $$('.tab[data-debug-tab]')) {
    tab.addEventListener('click', () => switchDebugTab(tab.dataset.debugTab));
  }

  // 检测统计 · 时间范围切换（近 3 天 / 近 7 天）
  for (const btn of $$('.seg-btn[data-range]')) {
    btn.addEventListener('click', () => {
      const group = btn.closest('.seg');
      for (const other of group.querySelectorAll('.seg-btn')) {
        other.classList.toggle('is-active', other === btn);
      }
    });
  }
  $('#btnCopyDebug')?.addEventListener('click', () => {
    const pane = $('.debug-pane.is-active');
    const pre = pane?.querySelector('pre');
    copyText(pre?.textContent || '');
  });

  // 会话详情复制
  $('#btnCopySession')?.addEventListener('click', () => {
    if (S.sessionJson) copyText(JSON.stringify(S.sessionJson, null, 2));
  });

  // 遮罩 / 抽屉关闭
  $('#scrim')?.addEventListener('click', closeAllDrawers);
  for (const btn of $$('[data-close-drawer]')) {
    btn.addEventListener('click', () => closeDrawer(btn.closest('.drawer')));
  }

  // 告警弹窗
  $('#btnAlertClose')?.addEventListener('click', closeAlert);
  for (const node of $$('[data-close-modal]')) {
    node.addEventListener('click', closeAlert);
  }
  $('#btnAlertDetail')?.addEventListener('click', () => {
    closeAlert();
    openDrawer('#debugDrawer');
    switchDebugTab('frame');
  });

  // 活体核验（在实时监控下方，由 gated 判定触发）
  $('#btnLxCamera')?.addEventListener('click', lxToggleCamera);
  $('#btnLxStart')?.addEventListener('click', lxStart);
  $('#btnLxManual')?.addEventListener('click', () => {
    const sid = S.selectedSid || S.frames.keys().next().value || '';
    const frame = sid ? S.frames.get(sid) : null;
    if (lxArm(sid, frame, 'manual', true)) toast('已手动触发活体核验（仅联调）', 'info', 2800);
  });
  $('#btnLxDisarm')?.addEventListener('click', () => {
    lxDisarm();
    toast('已退出本次活体核验，摄像头已释放', 'info', 2400);
  });
  $('#btnAlertLiveness')?.addEventListener('click', () => {
    const sid = S.alertSid || S.selectedSid;
    const frame = (sid && S.frames.get(sid)) || null;
    closeAlert();
    if (S.route !== 'live') setRoute('live', true);
    lxArm(sid, frame, 'alert', true);
  });
  $('#btnLxReset')?.addEventListener('click', () => {
    lxReset();
    toast('已重置核验流程', 'info', 1800);
  });
  $('#btnLxSettings')?.addEventListener('click', openSettings);
  $('#btnLxRetry')?.addEventListener('click', () => {
    if (S.lx.retryResolve) {
      const resolve = S.lx.retryResolve;
      S.lx.retryResolve = null;
      hideLxGuidance();
      resolve('retry');
    } else {
      hideLxGuidance();
    }
  });
  $('#btnLxMockGuidance')?.addEventListener('click', () => {
    if (!S.lx.running) { toast('请先开始核验，再触发引导重做模拟', 'warn'); return; }
    S.lx.mockGuidance = true;
    toast('下一段将返回 HTTP 200 + code=2103 引导', 'info', 3000);
  });
  $('#btnLxMockFail')?.addEventListener('click', () => {
    if (!S.lx.running) { toast('请先开始核验，再设置失败结果', 'warn'); return; }
    S.lx.mockFail = true;
    toast('本次收尾将返回未通过结果', 'warn', 3000);
  });

  // 键盘
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const alert = $('#alertModal');
    if (alert && !alert.hidden) { closeAlert(); return; }
    if (S.drawer) closeAllDrawers();
  });

  // 窗口尺寸
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawChart();
    }, 120);
  });

  // 标签页回前台
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    if (!cfg.demo) {
      refreshHealth();
      refreshSessions();
      if (S.ws.state !== 'open' && cfg.ws && !S.ws.authError) connectWS();
    }
    updateClock();
  });

  // 侧栏状态点击 → 设置
  $('#sideStatus')?.addEventListener('click', openSettings);
}

async function boot() {
  const params = new URLSearchParams(location.search);
  if (params.get('demo') === '1') cfg.demo = true;
  else if (params.get('demo') === '0') cfg.demo = false;
  bindEvents();
  updateClock();
  setInterval(updateClock, 1000);
  syncDemoToggles();
  syncLivenessUi();
  renderEvents();
  renderHistory();
  renderSystem();
  renderSelfCheck();
  renderStatus();
  renderSessions();
  renderLive();
  renderChart();
  renderMetrics();
  updateWatermark();
  setRoute('live', false);
  qaInit();

  if (cfg.demo) {
    startDemo();
    return;
  }

  await resolveBase();
  await refreshHealth();
  await refreshSessions();
  await refreshModelInfo(true);
  startPolling();
  if (cfg.ws) connectWS();
  renderAll();
  if (S.route === 'system') renderSystem();
  toast(`已连接 ${hostLabel(effectiveBase())}`, 'info', 2200);
}

/* 调试/自检用的只读入口：全部为无副作用的查询与演示控制 */
window.SV02 = {
  get state() { return S; },
  get config() { return cfg; },
  setRoute,
  refreshAll,
  // 纯函数，不碰状态：给 4号 造 2102 时直接喂 counters 验文案，不用真的让上游拒收
  insufficientReason,
  // counters 现在八键（帧/无结论/脸太小/补丁没脸/上游没脸/磨皮帧/上游超时/静音跳过）
  // 导出给 4号 直接喂对象验 chips，不用真的跑出这些情况
  counterItems,
  // 常问入口渲染也放出来：没有后端时可以直接喂 items 验版式
  qaRenderSuggestions,
  refreshSessions,
  setDemo,
  demoJumpTo,
  openSessionDrawer,
  openSettings,
  qaAsk: (question) => qaSend(question),
  qaReload: qaInit,
  showGateAlert: (sid) => {
    const frame = S.frames.get(sid || S.selectedSid);
    if (frame) showGateAlert(sid || S.selectedSid, frame);
  },
  drawChart,
};

boot().catch((err) => {
  console.error(err);
  toast(`页面初始化失败：${err.message}`, 'danger', 8000);
  const stack = $('#bannerStack');
  if (stack) {
    const node = el('div', 'banner');
    node.dataset.kind = 'danger';
    node.innerHTML = `<div class="banner-body"><b>页面初始化失败</b> · ${esc(err.message)}</div>`;
    stack.append(node);
  }
});

})();
