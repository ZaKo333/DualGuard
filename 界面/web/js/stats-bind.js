/**
 * 检测统计 ← /api/stats 绑定
 * ------------------------------------------------------------------
 * 这个页面原来是「预留端口」空壳（#statsMount 里一段说明文字）。1号 18:30
 * 交付了 GET /api/stats?range=week|month 之后，在这里把结果渲染进去。
 *
 * 约定：
 *   - 页面不重算任何指标，只展示后端给的聚合（口径由 1号 定：对外用 3 票
 *     确认后的 high，"样本为 0" 一律显示「—」，不填 0 也不填演示数据）。
 *   - 三种错误分开显示：401 要鉴权 / 404 路由还没做 / 网络或 CORS 被拦。
 *     混成一句「加载失败」的话，联调时分不清是谁的问题。
 *   - base 取外壳「连接设置」里的地址（monitor-live.js 那套配置键），
 *     取不到再退到 127.0.0.1:8000。
 */
(function () {
  'use strict';
  if (window.__statsBound) return;
  window.__statsBound = true;

  var host = document.getElementById('monStats');
  if (!host) return;

  var MON_CFG = 'sv02.console.cfg.v1';
  var SHELL_CFG = 'dg_cfg';
  var TIMEOUT = 15000;

  function readJSON(key) {
    try { return JSON.parse(localStorage.getItem(key) || '{}') || {}; } catch (e) { return {}; }
  }

  function base() {
    var b = (readJSON(MON_CFG).base || '').trim();
    if (!b) b = (readJSON(SHELL_CFG).svc || '').trim();
    // 只留 origin：老配置里可能还存着 `http://127.0.0.1:8011`（五号本地静态服）或带 `?bg=desktop`，
    // 打包后这两样都不存在 —— 前者连不上（页面显示 Failed to fetch），后者会把路径拼成
    // `/?bg=desktop/api/stats`（服务端回 405）。两者都按“没有配置”处理，回落到 8000。
    b = b.split('#')[0].split('?')[0].replace(/\/+$/, '');
    try {
      var u = new URL(b);
      if (!u.host || u.port === '8011') b = '';
    } catch (e) { b = ''; }
    if (!b) b = 'http://127.0.0.1:8000';
    return b.replace(/\/+$/, '');
  }

  function api(path) { return base() + path; }

  var mount = host.querySelector('#statsMount');
  var badge = host.querySelector('#statsPortBadge');
  var foot = host.querySelector('.port-foot');
  var refreshBtn = host.querySelector('#statsRefreshBtn');
  var segBtns = Array.prototype.slice.call(host.querySelectorAll('.seg-btn[data-range]'));
  if (!mount) return;

  // 接口只有 week / month 两档，把原来的「近 3 天 / 近 7 天」改成对得上的说法
  var RANGE_LABEL = { week: '近 7 天', month: '近 30 天' };
  segBtns.forEach(function (b, i) {
    var k = i === 0 ? 'week' : 'month';
    b.setAttribute('data-range', k);
    b.textContent = RANGE_LABEL[k];
  });

  var state = { range: 'week', status: 'idle', data: null, msg: '' };

  /* ---------------- 样式：自带一份，别去动 monitor-live.css ---------------- */
  function injectCSS() {
    if (document.getElementById('statsCss')) return;
    var css = [
      '.st-wrap{display:flex;flex-direction:column;gap:16px;padding:18px 20px 20px}',
      '.st-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}',
      '.st-k{border:1px solid rgba(16,24,40,.10);border-radius:12px;padding:13px 15px 12px;background:rgba(255,255,255,.66)}',
      '.st-k span{display:block;font-size:12px;color:#5d6979;letter-spacing:.02em}',
      '.st-k b{display:block;margin-top:6px;font-size:26px;line-height:1.1;font-weight:600;color:#161a20;letter-spacing:-.01em}',
      '.st-k small{display:block;margin-top:5px;font-size:11px;color:#8a94a3;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}',
      '.st-k.is-dim b{color:#9aa3b0}',
      '.st-two{display:grid;grid-template-columns:1fr 1fr;gap:12px}',
      '.st-block{border:1px solid rgba(16,24,40,.10);border-radius:12px;padding:14px 16px;background:rgba(255,255,255,.66)}',
      '.st-hd{display:flex;align-items:baseline;gap:8px;font-size:13px;font-weight:600;color:#161a20}',
      '.st-hd small{font-weight:400;font-size:11px;color:#8a94a3;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}',
      '.st-lat{display:flex;gap:18px;margin-top:12px;font-size:13px;color:#3b444f}',
      '.st-lat b{font-size:19px;font-weight:600;color:#161a20;margin-left:4px}',
      '.st-bar{display:flex;height:10px;border-radius:6px;overflow:hidden;margin-top:14px;background:rgba(16,24,40,.06)}',
      '.st-bar i{display:block;height:100%}',
      '.st-bar i.high{background:#b3261e}',
      '.st-bar i.grey{background:#c9a227}',
      '.st-bar i.low{background:#2f9e7a}',
      '.st-legend{display:flex;gap:16px;margin-top:10px;font-size:12px;color:#5d6979}',
      '.st-legend s{text-decoration:none;display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:6px}',
      '.st-days{display:flex;align-items:flex-end;gap:4px;height:86px;margin-top:14px}',
      '.st-days i{flex:1;min-width:4px;background:linear-gradient(180deg,#2f9e7a,#0e6b5e);border-radius:2px 2px 0 0;opacity:.85}',
    '.st-days-axis{display:flex;justify-content:space-between;margin-top:6px;font-size:10.5px;color:rgba(16,24,40,.42);font-variant-numeric:tabular-nums}',
      '.st-days-empty{height:86px;display:flex;align-items:center;justify-content:center;margin-top:14px;',
      '  border:1px dashed rgba(16,24,40,.14);border-radius:10px;font-size:12.5px;color:#8a94a3}',
      '.st-note{margin:2px 0 0;font-size:11.5px;line-height:1.6;color:#8a94a3}',
      '.st-err{border:1px solid rgba(192,42,58,.28);background:rgba(192,42,58,.06);border-radius:12px;',
      '  padding:16px 18px;font-size:13px;line-height:1.7;color:#8a2230}',
      '.st-err b{color:#a01b2c}',
      '.st-err code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;background:rgba(192,42,58,.09);padding:1px 5px;border-radius:4px}',
      '.st-loading{padding:26px 0;text-align:center;font-size:13px;color:#8a94a3}',
      '@media (max-width:1180px){.st-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.st-two{grid-template-columns:1fr}}'
    ].join('');
    var s = document.createElement('style');
    s.id = 'statsCss';
    s.textContent = css;
    document.head.appendChild(s);
  }

  /* ---------------- 小工具 ---------------- */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function int(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    return isFinite(n) ? n.toLocaleString('zh-CN') : '—';
  }
  function pct(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return (n <= 1 ? n * 100 : n).toFixed(1) + '%';
  }
  function ms(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    // 五位数毫秒在卡片里太挤，超过 1 秒按秒显示（16375 → 16.4 s）
    return n >= 1000 ? (n / 1000).toFixed(1) + ' s' : Math.round(n) + ' ms';
  }

  function setBadge(text, cls) {
    if (!badge) return;
    badge.textContent = text;
    badge.className = 'badge ' + (cls || 'badge-neutral');
  }

  /* ---------------- 渲染 ---------------- */
  function render() {
    injectCSS();
    mount.setAttribute('data-filled', state.status === 'ok' ? 'true' : 'false');

    if (state.status === 'loading') {
      mount.innerHTML = '<div class="st-loading">正在读取 /api/stats …</div>';
      setBadge('读取中', 'badge-neutral');
      return;
    }

    if (state.status === 'error') {
      var kind = state.kind || 'net';
      var head = {
        auth: '需要鉴权（401）',
        notfound: '接口还不存在（404）',
        net: '请求被拦下或服务没起来',
        timeout: '请求超时'
      }[kind] || '读取失败';
      var hint = {
        auth: '在「连接设置」里配好 token，或让后端把这个路由加进免鉴权白名单。',
        notfound: '后端还没有 <code>/api/stats</code> 这个路由。',
        net: '确认 ' + esc(base()) + ' 在跑（本地就是 8000）；服务刚起来时等几秒会自动重取。',
        timeout: '后端 ' + (TIMEOUT / 1000) + ' 秒内没响应。'
      }[kind] || '';
      mount.innerHTML = '<div class="st-err"><b>' + head + '</b><br>' + hint +
        '<br><span style="opacity:.75">' + esc(state.msg || '') + '</span></div>';
      setBadge(kind === 'auth' ? '需鉴权' : '未接入', kind === 'auth' ? 'badge-warning' : 'badge-danger');
      return;
    }

    if (state.status !== 'ok' || !state.data) {
      mount.innerHTML = '<div class="st-loading">还没有数据</div>';
      return;
    }

    var d = state.data;
    var t = d.totals || {};
    var fa = d.first_alarm_ms || {};
    var lv = d.by_level || {};
    var days = Array.isArray(d.by_day) ? d.by_day : [];
    var hi = Number(lv.high || 0), gr = Number(lv.grey || 0), lo = Number(lv.low || 0);
    var sum = hi + gr + lo;

    function seg(k, v, cls) {
      return sum > 0 && v > 0 ? '<i class="' + cls + '" style="width:' + (v / sum * 100).toFixed(2) + '%"></i>' : '';
    }

    var dayHTML;
    if (!days.length) {
      dayHTML = '<div class="st-days-empty">暂无按天数据 · 账本还没有已结束的会话</div>';
    } else {
      /* 柱子画「当天会话数」，命中数是副读（tooltip）—— 之前优先取 ai_hits，
         结果全是 0 的日子只剩 2px 头发丝，看着像图坏了。 */
      var rows = days.map(function (x) {
        if (x == null) return { day: '', n: 0, hits: 0 };
        if (typeof x === 'number') return { day: '', n: x, hits: 0 };
        var n = Number(x.sessions != null ? x.sessions : (x.count != null ? x.count : 0)) || 0;
        var hits = Number(x.ai_hits != null ? x.ai_hits : (x.hits != null ? x.hits : 0)) || 0;
        return { day: String(x.date || x.day || ''), n: n, hits: hits };
      });
      var max = Math.max.apply(null, rows.map(function (r) { return r.n; }).concat([1]));
      var firstDay = rows[0] && rows[0].day ? rows[0].day.slice(5) : '';
      var lastDay = rows[rows.length - 1] && rows[rows.length - 1].day ? rows[rows.length - 1].day.slice(5) : '';
      dayHTML = '<div class="st-days">' + rows.map(function (r) {
        var h = r.n > 0 ? Math.max(6, Math.round(r.n / max * 84)) : 2;
        var tip = (r.day || '—') + ' · ' + r.n + ' 场会话 · ' + r.hits + ' 次命中';
        return '<i style="height:' + h + 'px" title="' + tip + '"></i>';
      }).join('') + '</div>' +
        '<div class="st-days-axis"><span>' + (firstDay || '') + '</span><span>' + (lastDay || '') + '</span></div>';
    }

    mount.innerHTML =
      '<div class="st-wrap">' +
        '<div class="st-kpis">' +
          '<div class="st-k"><span>会话数</span><b>' + int(t.sessions) + '</b><small>totals.sessions</small></div>' +
          '<div class="st-k"><span>AI 命中</span><b>' + int(t.ai_hits) + '</b><small>totals.ai_hits</small></div>' +
          '<div class="st-k' + (t.hit_rate == null ? ' is-dim' : '') + '"><span>命中率</span><b>' + pct(t.hit_rate) + '</b><small>totals.hit_rate</small></div>' +
          '<div class="st-k"><span>实时在场</span><b>' + int(d.live) + '</b><small>live</small></div>' +
        '</div>' +
        '<div class="st-two">' +
          '<div class="st-block">' +
            // 2号 13:4x：起点是「会话建立」（= 点开始采集那一刻），既不是句末也不是起播，写在标题的 tooltip 里
            '<div class="st-hd" title="从会话建立（点「开始采集」那一刻）起算，到 3 票确认的 high 为止">首警时延 <small>first_alarm_ms</small></div>' +
            '<div class="st-lat"><span>P50<b>' + ms(fa.p50) + '</b></span><span>P95<b>' + ms(fa.p95) + '</b></span></div>' +
            '<div class="st-note" style="margin-top:8px">样本 ' + int(fa.samples) + ' 次' +
              (Number(fa.samples || 0) === 0 ? ' · 需要在会话内打点，当前没有样本' : '') + '</div>' +
          '</div>' +
          '<div class="st-block">' +
            '<div class="st-hd">级别分布 <small>by_level</small></div>' +
            '<div class="st-bar">' + seg('high', hi, 'high') + seg('grey', gr, 'grey') + seg('low', lo, 'low') + '</div>' +
            '<div class="st-legend">' +
              '<span><s style="background:#b3261e"></s>高危 ' + int(hi) + '</span>' +
              '<span><s style="background:#c9a227"></s>灰区 ' + int(gr) + '</span>' +
              '<span><s style="background:#2f9e7a"></s>低危 ' + int(lo) + '</span>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="st-block">' +
          '<div class="st-hd">按天趋势 <small>by_day</small></div>' +
          dayHTML +
        '</div>' +
        (d.note ? '<p class="st-note">' + esc(firstSentence(d.note)) + '</p>' : '') +
      '</div>';

    setBadge('已接入', 'badge-safe');
  }

  // 2号 18:2x：面板是给评委扫一眼的，note 只留首句；全文放到会话抽屉里排障用。
  // 后端用「；」分隔每个字段「从几点开始有值」，所以切第一个分号就够。
  function firstSentence(s) {
    var t = String(s || '').trim();
    var i = t.indexOf('；');
    if (i < 0) i = t.indexOf(';');
    return i < 0 ? t : t.slice(0, i) + '…';
  }

  /* ---------------- 请求 ---------------- */
  function load() {
    state.status = 'loading';
    render();
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { state.timedOut = true; if (ctrl) ctrl.abort(); }, TIMEOUT);

    fetch(api('/api/stats?range=' + encodeURIComponent(state.range)), {
      method: 'GET',
      headers: { 'Accept': 'application/json' },
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (r) {
      if (r.status === 401 || r.status === 403) { state.kind = 'auth'; throw new Error('HTTP ' + r.status); }
      if (r.status === 404) { state.kind = 'notfound'; throw new Error('HTTP 404'); }
      if (!r.ok) { state.kind = 'net'; throw new Error('HTTP ' + r.status); }
      return r.json();
    }).then(function (json) {
      clearTimeout(timer);
      state.status = 'ok';
      state.retry = 0;
      state.data = json || {};
      state.msg = '';
      if (foot) {
        foot.innerHTML = '<span class="mono">GET /api/stats?range=' + esc(state.range) + ' · 已接入</span>' +
          '<span>' + esc(RANGE_LABEL[state.range] || state.range) + ' · 数据由后端账本聚合，页面不重算</span>';
      }
      render();
    }).catch(function (err) {
      clearTimeout(timer);
      state.status = 'error';
      if (state.timedOut) { state.kind = 'timeout'; state.timedOut = false; }
      else if (!state.kind) { state.kind = 'net'; }
      state.msg = (err && err.message) || String(err);
      // 失败时脚注不能还留着模板里的「待对接」——接口其实已经接了，是这一次没拿到
      if (foot) {
        foot.innerHTML = '<span class="mono">GET /api/stats?range=' + esc(state.range) + ' · 未取到</span>' +
          '<span>' + esc(RANGE_LABEL[state.range] || state.range) + ' · 恢复后自动重取</span>';
      }
      render();
      // 冷启动期服务端 8~20 秒才 LISTEN，这一次没拿到不代表接口没接；自己重取几次，
      // 免得用户看到「请求超时」就以为统计坏了（12-11 队友测试反馈）。
      if (state.kind !== 'auth' && state.kind !== 'notfound' && (state.retry || 0) < 3) {
        state.retry = (state.retry || 0) + 1;
        clearTimeout(retryTimer);
        retryTimer = setTimeout(function () { load(); }, state.retry === 1 ? 1500 : 3000);
      } else {
        state.retry = 0;
      }
    });
  }

  var retryTimer = null;

  /* ---------------- 交互 ---------------- */
  function setRange(r, silent) {
    state.range = r;
    segBtns.forEach(function (b) {
      var on = b.getAttribute('data-range') === r;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    if (!silent) load();
  }

  segBtns.forEach(function (b) {
    b.addEventListener('click', function () {
      var r = b.getAttribute('data-range');
      if (r && r !== state.range) setRange(r);
    });
  });
  if (refreshBtn) refreshBtn.addEventListener('click', function () { load(); });

  setRange('week', true);
  load();
})();
