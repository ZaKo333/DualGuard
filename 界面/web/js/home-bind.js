/**
 * 首页侧栏 KPI ← /api/stats + /api/sessions 绑定
 * ------------------------------------------------------------------
 * 原来这四个格子是写死的 0 / 空（`index.html` 的 #paneB）。2号 12-09 10:25 的
 * 任务下发里 G4 点名要它接真接口，验收标准是「数值非硬编码」「sessions=0 时不显示 0」。
 *
 * 口径（不在这层重算，只挑后端字段）：
 *   今日鉴真   = by_day[] 里 date == 今天的 sessions 之和
 *                账本完全为空（by_day 一个元素都没有）→ 显示「—」，因为那时
 *                「今天 0 次」和「账本没跑起来」在数据上分不开。
 *   高危拦截   = by_level.high（对外只算 3 票确认后的 high，2号 19:26 定的）
 *   首警时延   = first_alarm_ms.p50；samples == 0 时显示「—」
 *                （标签从「平均耗时」改成这个，因为接口没有 avg_duration_s）
 *   最近记录   = /api/sessions 的 recent[0]
 *
 * 和 stats-bind.js 一样：三种错误分开，不填演示数据。
 */
(function () {
  'use strict';
  if (window.__homeBound) return;
  window.__homeBound = true;

  var sc = document.querySelector('[data-label="首页"] .pgcol-b .sc');
  if (!sc) return;

  var kpis = Array.prototype.slice.call(sc.querySelectorAll('.sc-k'));
  var recentBox = sc.querySelector('.sc-recent');
  if (kpis.length < 3 || !recentBox) return;

  var MON_CFG = 'sv02.console.cfg.v1';
  var SHELL_CFG = 'dg_cfg';
  var TIMEOUT = 8000;
  var POLL = 15000;

  function readJSON(key) {
    try { return JSON.parse(localStorage.getItem(key) || '{}') || {}; } catch (e) { return {}; }
  }
  function base() {
    var b = (readJSON(MON_CFG).base || '').trim();
    if (!b) b = (readJSON(SHELL_CFG).svc || '').trim();
    if (!b) b = 'http://127.0.0.1:8000';
    return b.replace(/\/+$/, '');
  }
  function token() {
    var t = (readJSON(SHELL_CFG).token || '').trim();
    return t || 'dev-token';
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function req(path, withToken) {
    var ctl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, TIMEOUT) : 0;
    var opt = { headers: {} };
    if (withToken) opt.headers['X-API-Key'] = token();
    if (ctl) opt.signal = ctl.signal;
    return fetch(base() + path, opt).then(function (r) {
      if (timer) clearTimeout(timer);
      if (!r.ok) { var e = new Error('HTTP ' + r.status); e.status = r.status; throw e; }
      return r.json();
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  /* ---------------- 渲染 ---------------- */
  function setKpi(i, value, opts) {
    var row = kpis[i].querySelector('.sc-row b');
    if (!row) return;
    var txt = value == null || value === '' ? '—' : String(value);
    row.textContent = txt;
    row.classList.toggle('is-dim', txt === '—');
    if (opts && opts.bad) row.classList.add('sc-danger');
    else row.classList.remove('sc-danger');
    var bar = kpis[i].querySelector('.sc-bar');
    if (bar) {
      var cells = bar.querySelectorAll('span');
      var lit = opts && opts.lit != null ? Math.max(0, Math.min(cells.length, opts.lit)) : 0;
      for (var k = 0; k < cells.length; k++) cells[k].classList.toggle('is-on', k < lit);
    }
  }

  function todayStr() {
    var d = new Date();
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  function renderStats(d) {
    var days = Array.isArray(d.by_day) ? d.by_day : [];
    var today = todayStr();
    var todayN = null;
    if (days.length) {
      todayN = 0;
      days.forEach(function (x) { if (x && x.date === today) todayN += Number(x.sessions) || 0; });
    }
    setKpi(0, todayN, { lit: todayN ? Math.min(5, todayN) : 0 });

    var lv = d.by_level || {};
    var high = lv.high == null ? null : Number(lv.high);
    setKpi(1, high, { bad: high > 0, lit: high ? Math.min(5, high) : 0 });

    var fa = d.first_alarm_ms || {};
    var p50 = fa.samples ? fa.p50 : null;
    // 16375ms 这种五位数在卡片里太挤，超过 1 秒就换成「16.4 s」
    var p50Text = null;
    if (p50 != null) {
      var n = Number(p50);
      p50Text = n >= 1000 ? (n / 1000).toFixed(1) + ' s' : Math.round(n) + ' ms';
    }
    setKpi(2, p50Text, { lit: 0 });

    // 标签对齐口径：第 3 格原来是「平均耗时」，接口没有这个数
    var t0 = kpis[0].querySelector('.sc-t');
    var t2 = kpis[2].querySelector('.sc-t');
    if (t0 && t0.textContent.trim() === '今日鉴真') t0.textContent = '今日鉴真';
    if (t2 && t2.textContent.trim() === '平均耗时') t2.textContent = '首警时延';
  }

  function renderRecent(list) {
    var head = '<div class="sc-rh"><span>最近记录</span><span class="sc-all">全部</span></div>';
    var emptyHTML = '<div class="sc-empty">还没有记录<br>鉴真结束后显示会话与结论</div>';
    if (!list || !list.length) {
      if (!recentBox.querySelector('.sc-empty')) recentBox.innerHTML = head + emptyHTML;
      return;
    }
    // 接口给几条画几条（最多 3 条）。以前只画第一条，1号 提过「接口给 3 条但卡片只显示 1 条」。
    var rows = list.slice(0, 3).map(function (x) {
      x = x || {};
      var level = String(x.level || x.verdict || '').toLowerCase();
      var isHigh = level === 'high' || level === 'danger' || level === 'alert';
      // sid 形如 127.0.0.1-1796807927-0，前缀对看的人没意义，去掉更像一串编号
      var title = x.title || String(x.sid || x.id || '').replace(/^[\d.]+-/, '') || '未命名会话';
      var when = x.ended_at || x.started_at || '';
      if (typeof when === 'number') when = new Date(when * 1000).toLocaleString('zh-CN', { hour12: false });
      return '<div class="sc-item">' +
        '<div class="sc-it"><b' + (isHigh ? ' class="sc-danger"' : '') + '>' + esc(title) + '</b>' +
        '<span>' + esc(when) + '</span></div></div>';
    }).join('');
    recentBox.innerHTML = head + rows;
  }

  function renderError() {
    setKpi(0, null, {}); setKpi(1, null, {}); setKpi(2, null, {});
    kpis[0].setAttribute('title', '读不到 /api/stats：' + base() + ' 可能在重启');
  }

  function tick() {
    if (document.hidden) return;
    req('/api/stats?range=week', false).then(renderStats).catch(renderError);
    req('/api/sessions', true).then(function (d) {
      var recent = (d && d.recent) || [];
      if (recent.length) return renderRecent(recent);
      // 进程内的 recent 重启即空，退回落盘账本（和「历史回看」用同一条接口）
      return req('/api/stats/sessions?limit=3', false).then(function (led) {
        renderRecent((led && led.items) || []);
      });
    }).catch(function () { /* 没会话或者 401 都保持空态，不刷红 */ });
  }

  /* ---------------- 自带样式（不动外壳的 .sc-* 定义） ---------------- */
  function injectCSS() {
    if (document.getElementById('homeBindCss')) return;
    var st = document.createElement('style');
    st.id = 'homeBindCss';
    st.textContent = [
      '[data-label="首页"] .pgcol-b .sc-row b.is-dim{color:#b3b9c2}',
      '[data-label="首页"] .pgcol-b .sc-bar span.is-on{opacity:1}',
      '[data-label="首页"] .pgcol-b .sc-bar span{opacity:.22}',
      '[data-label="首页"] .pgcol-b .sc-bar.sc-bar-mute span{opacity:.22}',
      '[data-label="首页"] .pgcol-b .sc-item{margin-top:6px}',
      '[data-label="首页"] .pgcol-b .sc-it{display:flex;flex-direction:column;gap:2px;font-size:12px;line-height:1.35}',
      '[data-label="首页"] .pgcol-b .sc-it b{font-weight:600;color:#161a20;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '[data-label="首页"] .pgcol-b .sc-it span{color:#8a94a3;font-size:11px}',
      '[data-label="首页"] .pgcol-b .sc-all{cursor:pointer}'
    ].join('');
    document.head.appendChild(st);
  }

  injectCSS();
  // 用事件委托：renderRecent 每次都会重写 innerHTML，直接绑在 .sc-all 上
  // 第一次刷新之后就失效了（点了没反应）。
  recentBox.addEventListener('click', function (e) {
    var t = e.target;
    while (t && t !== recentBox) {
      if (t.classList && t.classList.contains('sc-all')) {
        var b = document.querySelector('.m-item[data-label="历史回看"]');
        if (b) b.click();
        return;
      }
      t = t.parentNode;
    }
  });

  tick();
  setInterval(tick, POLL);
})();
