/* 桌宠管理页（5号 · 2026-12-08）
 * ---------------------------------------------------------------
 * 这一页是「人看的页面层」：把桌宠现在散在托盘菜单、命令行参数里的开关
 * 变成看得见、改得动、撤得回的东西。球本体和状态内容不在这一层。
 *
 * 接口契约（schema 见 设计与开发文档\04-接口与实现\47-桌宠设置接口.md）：
 *   GET    /healthz                 免 token   服务连通性
 *   GET    /api/pet/settings        免 token   读设置（未上线时 401/404）
 *   PUT    /api/pet/settings        必带 token 写设置（整对象覆盖）
 *   GET    /api/pet/state           必带 token 最新状态快照
 *   GET    /api/pet/history?n=8     必带 token 最近播报
 *   POST   /api/pet/event           必带 token {status,message,message_level}
 *   DELETE /api/pet/consent         必带 token 撤销麦克风授权（尚无此接口）
 *
 * 后端没就绪时分三种态如实显示，不假装有数据：live / 未接入 / 读取失败。
 */
(function () {
  'use strict';

  var CFG_KEY = 'dg_cfg';
  var POLL_MS = 5000;
  var TIMEOUT_MS = 8000;

  function cfg() {
    try { return JSON.parse(localStorage.getItem(CFG_KEY) || '{}'); } catch (e) { return {}; }
  }
  function base() {
    // svc 里可能混进 query/hash（旧版本把 location.href 写进去了），
    // 直接拼路径会变成 ...:8000/?bg=desktop/api/pet/xxx → 405。这里只留 origin。
    var s = String(cfg().svc || '').trim().split('#')[0].split('?')[0];
    s = s.replace(/\/+$/, '');
    return s || 'http://127.0.0.1:8000';
  }
  function token() { return (cfg().token || 'dev-token'); }

  // 与后端 MicConfig / ball.set_scale() / _emit() 一一对应
  var DEFAULTS = {
    version: 1,
    listen_enabled: true,
    min_speech_dbfs: 0.35,
    level_filter: 'warn_danger',
    ball_scale: 0.875,
    gate_enabled: true
  };
  var LEVELS = [
    { k: 'all', t: '全部', s: 'info / warn / danger 都弹' },
    { k: 'warn_danger', t: 'warn + danger', s: '忽略 info' },
    { k: 'danger_only', t: '只弹 danger', s: '最安静' }
  ];
  var SIZES = [
    { k: 0.75, px: 48 },
    { k: 0.875, px: 56 },
    { k: 1.0, px: 64 }
  ];
  var STATUS_CN = {
    idle: '待机', listening: '正在听', thinking: '送鉴真', alert: '高危', educate: '科普', error: '异常'
  };
  var SETTINGS_PATH = '%LOCALAPPDATA%\\ShenYingGuard\\pet_settings.json';

  // ---------------- 请求 ----------------
  function req(method, path, body, withToken) {
    var opt = { method: method, headers: {} };
    if (withToken) opt.headers['X-API-Key'] = token();
    if (body !== undefined) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    // 没有超时的话，后端把连接挂住时 promise 永远不落地，5 秒一轮会越堆越多
    var ac = null;
    try { ac = new AbortController(); opt.signal = ac.signal; } catch (e) {}
    var timer = ac ? setTimeout(function () { try { ac.abort(); } catch (e) {} }, TIMEOUT_MS) : 0;
    var t0 = Date.now();
    return fetch(base() + path, opt).then(function (r) {
      return r.text().then(function (txt) {
        if (timer) clearTimeout(timer);
        var ms = Date.now() - t0;
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = null; }
        return { ok: r.ok, status: r.status, data: data, raw: txt, ms: ms };
      });
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  // ---------------- 状态 ----------------
  var S = {
    settings: null,
    draft: null,
    settingsState: 'loading',
    settingsMsg: '',
    state: null,
    stateState: 'loading',
    hist: null,
    histState: 'loading',
    health: null,
    healthState: 'loading',
    consent: null,
    consentState: 'loading',
    confirmRevoke: false,   // 撤销是破坏性动作，先亮一次「确认撤销 / 取消」
    revokedJustNow: false,  // 刚撤成功，卡里留一句结果，别让状态无声地变
    moreOpen: false,
    busy: false,
    note: ''
  };
  var elMain = null, elSide = null, secEl = null;

  function dirty() {
    if (!S.draft) return false;
    var a = JSON.stringify(S.draft), b = JSON.stringify(S.settings || DEFAULTS);
    return a !== b;
  }
  function setNote(txt, kind) {
    S.note = txt;
    var n = document.getElementById('petNote');
    if (!n) return;
    n.textContent = txt || '';
    n.className = 'pet-note' + (kind ? ' is-' + kind : '');
  }

  // ---------------- 样式 ----------------
  function injectCss() {
    if (document.getElementById('petCss')) return;
    var st = document.createElement('style');
    st.id = 'petCss';
    st.textContent = [
      '.pet-root{display:flex;flex-direction:column;gap:16px}',
      '.pet-card{background:#FDFCFA;border:1px solid rgba(0,0,0,.07);border-radius:18px;',
      '  box-shadow:0 1px 2px rgba(15,23,42,.04),0 8px 24px rgba(15,23,42,.04);padding:20px 22px}',
      '.pet-ch{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:14px}',
      '.pet-eyebrow{display:block;font-size:10px;letter-spacing:.14em;text-transform:uppercase;',
      '  color:rgba(0,0,0,.36);margin-bottom:6px}',
      '.pet-ct{font-size:15px;font-weight:600;letter-spacing:.01em;color:#111}',
      '.pet-cs{font-size:11.5px;color:rgba(0,0,0,.42)}',
      '.pet-row{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;',
      '  padding:13px 0;border-top:1px solid rgba(0,0,0,.055)}',
      '.pet-row:first-of-type{border-top:0;padding-top:2px}',
      '.pet-rl{flex:1 1 auto;min-width:0}',
      '.pet-row > :not(.pet-rl){flex:0 0 auto}',
      '.pet-rt{font-size:13px;color:#1c1c1e}',
      '.pet-rd{font-size:11.5px;line-height:1.55;color:rgba(0,0,0,.42);margin-top:3px}',
      '.pet-seg{display:inline-flex;background:#F1EFEA;border-radius:10px;padding:3px;gap:2px}',
      '.pet-seg button{border:0;background:transparent;font:inherit;font-size:12px;color:rgba(0,0,0,.55);',
      '  padding:7px 12px;border-radius:8px;cursor:pointer;white-space:nowrap}',
      '.pet-seg button:hover{color:#111}',
      '.pet-seg button.is-on{background:#fff;color:#111;box-shadow:0 1px 2px rgba(0,0,0,.1)}',
      '.pet-sw{position:relative;flex:0 0 auto;width:46px;height:26px;border-radius:999px;background:#E3E0DA;',
      '  border:0;cursor:pointer;transition:background .18s}',
      '.pet-sw i{position:absolute;top:3px;left:3px;width:20px;height:20px;border-radius:50%;background:#fff;',
      '  box-shadow:0 1px 3px rgba(0,0,0,.2);transition:transform .18s}',
      '.pet-sw.is-on{background:#1D3D34}',
      '.pet-sw.is-on i{transform:translateX(20px)}',
      '.pet-slider{display:flex;align-items:center;gap:12px;min-width:230px}',
      '.pet-slider input[type=range]{flex:1;accent-color:#1D3D34;height:4px}',
      '.pet-num{font-size:12px;color:#1c1c1e;font-variant-numeric:tabular-nums;min-width:44px;text-align:right}',
      '.pet-btn{border:1px solid rgba(0,0,0,.1);background:#fff;color:#1c1c1e;font:inherit;font-size:12.5px;',
      '  padding:9px 16px;border-radius:10px;cursor:pointer}',
      '.pet-btn:hover{border-color:rgba(0,0,0,.2)}',
      '.pet-btn:disabled{opacity:.42;cursor:not-allowed}',
      '.pet-btn-primary{background:#1D3D34;border-color:#1D3D34;color:#fff}',
      '.pet-btn-primary:hover{background:#17322a}',
      '.pet-btn-danger{color:#B3261E;border-color:rgba(179,38,30,.28)}',
      '.pet-actions{display:flex;flex-direction:column;gap:8px}',
    '.pet-act{width:100%;justify-content:center;text-align:center}',
      '.pet-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}',
      '.pet-k{background:#F7F6F3;border-radius:12px;padding:12px 14px}',
      '.pet-k span{display:block;font-size:11px;color:rgba(0,0,0,.42);margin-bottom:5px}',
      '.pet-k b{font-size:16px;font-weight:600;letter-spacing:.01em;color:#111}',
      '.pet-k b.is-bad{color:#B3261E}',
      '.pet-list{display:flex;flex-direction:column;gap:0}',
      '.pet-it{display:flex;align-items:flex-start;gap:10px;padding:10px 0;border-top:1px solid rgba(0,0,0,.055)}',
      '.pet-it:first-child{border-top:0;padding-top:0}',
      '.pet-dot{flex:0 0 auto;width:7px;height:7px;border-radius:50%;background:#C7C3BB;margin-top:6px}',
      '.pet-dot.danger{background:#FF3B30}.pet-dot.warn{background:#FF9F0A}.pet-dot.info{background:#32ADE6}',
      '.pet-itx{min-width:0;flex:1}',
      '.pet-itm{font-size:12.5px;line-height:1.5;color:#1c1c1e;word-break:break-word}',
      '.pet-itt{font-size:11px;color:rgba(0,0,0,.36);margin-top:2px;font-variant-numeric:tabular-nums}',
    '.pet-src{font-style:normal;margin-left:6px;padding:1px 5px;border-radius:5px;font-size:10px;background:rgba(16,24,40,.06)}',
    '.pet-src[data-src="direct"]{color:#B23A2C;background:rgba(178,58,44,.08)}',
    '.pet-src[data-src="cycle"]{color:rgba(16,24,40,.5)}',
    '.pet-silent{font-style:normal;margin-left:6px;padding:1px 5px;border-radius:5px;background:rgba(16,24,40,.06);color:rgba(16,24,40,.55);font-size:10px}',
      '.pet-empty{font-size:12px;color:rgba(0,0,0,.4);padding:14px 0;text-align:center}',
      '.pet-note{font-size:11.5px;color:rgba(0,0,0,.45);min-height:16px;margin-top:10px}',
      '.pet-note.is-ok{color:#1D6E52}.pet-note.is-bad{color:#B3261E}',
      '.pet-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-top:14px;margin-top:4px;',
      '  border-top:1px solid rgba(0,0,0,.055)}',
      '.pet-banner{display:flex;gap:9px;align-items:flex-start;background:#FFF8E6;border:1px solid #F2E2B8;',
      '  color:#6B4E12;border-radius:12px;padding:11px 14px;font-size:11.5px;line-height:1.6}',
      '.pet-path{font-family:ui-monospace,Consolas,monospace;font-size:11px;color:rgba(0,0,0,.5);',
      '  background:#F1EFEA;border-radius:6px;padding:2px 6px;display:inline-block;margin-top:6px}',
      // 折叠卡：连通性 / 播报记录
      '.pet-more{padding:0}',
      '.pet-more-sum{display:flex;align-items:baseline;justify-content:space-between;gap:8px;',
      '  padding:15px 14px;cursor:pointer;list-style:none;font-size:12.5px;color:#1c1c1e}',
      '.pet-more-sum > span{flex:0 1 auto;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.pet-more-sum .pet-more-meta{flex:0 0 auto;white-space:nowrap;font-size:11.5px;color:#6b7280;font-weight:400}',
      '.pet-more-sum::-webkit-details-marker{display:none}',
      '.pet-more-sum::after{content:"";flex:0 0 auto;width:0;height:0;margin-left:8px;align-self:center;',
      '  border-left:4.5px solid transparent;border-right:4.5px solid transparent;',
      '  border-top:5.5px solid rgba(16,24,40,.38);transition:transform .18s}',
      '.pet-more[open] .pet-more-sum::after{transform:rotate(180deg)}',
      '.pet-more[open] .pet-more-sum{border-bottom:1px solid rgba(0,0,0,.055)}',
      '.pet-sub{padding:16px 20px 20px}',
      '.pet-sub + .pet-sub{border-top:1px solid rgba(0,0,0,.055)}',
      '.pet-sub .pet-ch{margin-bottom:10px}',
      '.pet-meet{display:flex;align-items:flex-start;gap:9px;margin-top:12px;padding:10px 12px;border-radius:10px;background:#F7F6F3}',
      '.pet-meet.is-on{background:#FFF8EA}',
      '.pet-meet.is-warn{background:#FFF6E5;border:1px solid rgba(183,121,31,.22)}',
      '.pet-meet > div{min-width:0}',
      '.pet-meet b{display:block;font-size:12.5px;font-weight:600;color:#111;line-height:1.3}',
      '.pet-meet span{display:block;margin-top:2px;font-size:11.5px;color:rgba(0,0,0,.45);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '@media (max-width:1180px){.pet-slider{min-width:180px}}'
    ].join('');
    document.head.appendChild(st);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  // 2号 13:4x：直判/周期要挂在**随包**的桌宠管理页（desktop-pet 已停用）。
  // 后端还没发 direct 时返回空串 —— 不占位、不显示「—」。
  function srcTag(o) {
    // 2号 13:25：`direct` 是**每条结论**的标记，不是监听模式的持久标记。
    // idle 心跳没有这个字段，后端 _enrich() 会兜成 false —— 那会在空闲时误显示「周期」。
    // 所以只在结论事件上显示（idle 一概不显示），演示优先走前端这一侧，不动 exe。
    if (!o || o.status === 'idle') return '';
    if (o.direct === true) return '<i class="pet-src" data-src="direct" title="单句直判：这一句说完就判，不等周期窗口">直判</i>';
    if (o.direct === false) return '<i class="pet-src" data-src="cycle" title="周期复核：按窗口聚合后判定">周期</i>';
    return '';
  }
  // 圈问号：详细说明挂 hover，页面上只留一句话
  function q(tip, left) {
    return '<span class="dg-q' + (left ? ' tip-left' : '') + '" tabindex="0" data-tip="' + esc(tip) + '">?</span>';
  }
  function hhmmss(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    function p(n) { return n < 10 ? '0' + n : '' + n; }
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  // 会议状态带。两条来源：
  //   ① 1号 2026-12-10 16:57 起，/api/pet/state 顶层有 `gate`（四值）+ 后端写好的 `message`，
  //      页面不自己拼文案，只决定颜色；
  //   ② 老版本只上报 meeting{active,...}（12-09 的形状），按它兜底。
  var MEET_APP = { wemeeting: '腾讯会议', qq: 'QQ', wechat: '微信', unknown: '其它会议' };
  function meetBar(st) {
    var gate = st && st.gate;
    var msg = st && st.message;
    // in_meeting：正常态，不占一行
    if (gate === 'in_meeting') return '';
    if (gate === 'not_in_meeting') {
      // 门控拦住 = 完全没在听。后端会把这句话同时写进 state.message（心跳），
      // 上面「最新一条」已经显示过一次了，这里只说「该怎么做」，不重复正文。
      // 但有一种情况后端那句话是误导：meeting.active=true（窗口看着像会议）而 app 认不出来，
      // 后端仍返回 not_in_meeting，心跳却说「当前不在会议里」—— 现场看就是自相矛盾。
      // 这种时候按「认不出软件」说人话，并给出两条出路。
      var m0 = (st && st.meeting) || null;
      if (m0 && m0.active === true) {
        var appRaw = String(m0.app || '').toLowerCase();
        // 后端把认不出写成中文「未知」（不是 "unknown"），两个都要当成"没认出来"
        var known = appRaw && appRaw !== 'unknown' && appRaw !== '未知' && appRaw !== '其它会议';
        return '<div class="pet-meet is-warn"><span class="pet-dot warn"></span>' +
          '<div><b>会议窗口开着，但没认出是哪家软件</b>' +
          '<span>' + (known
            ? '认出来的应用是「' + esc(m0.app) + '」，但它不在放行名单里。'
            : '认不出会议软件时默认不收音。') +
          '用腾讯会议 / QQ / 微信开会，或设 SHENYING_GATE_UNKNOWN_MEETING=1「认不出也放行」。</span></div></div>';
      }
      return '<div class="pet-meet is-warn"><span class="pet-dot warn"></span>' +
        '<div><b>门控拦着，音频不进流程</b>' +
        '<span>' + esc(msg && msg !== '当前不在会议里，未开始监听' ? msg : '要一直听，在下面「会议门控」关掉即可（或启动时带 --no-meeting-gate）') + '</span></div></div>';
    }
    if (gate === 'unknown_allowed') {
      return '<div class="pet-meet is-off"><span class="pet-dot"></span>' +
        '<div><b>' + esc(msg || '未识别到会议，按放行处理（一直在听）') + '</b></div></div>';
    }
    if (gate === 'off') {
      return '<div class="pet-meet is-off"><span class="pet-dot"></span>' +
        '<div><b>' + esc(msg || '门控已关闭：一直在听') + '</b></div></div>';
    }
    var m = st && st.meeting;
    if (!m || typeof m !== 'object') {
      return '<div class="pet-meet is-off"><span class="pet-dot"></span>' +
        '<div><b>会议状态未上报</b><span>桌宠进程还没把 meeting / gate 字段发上来</span></div></div>';
    }
    if (!m.active) {
      return '<div class="pet-meet is-off"><span class="pet-dot"></span>' +
        '<div><b>未在会议中</b><span>检测到会议进程后自动开始监听</span></div></div>';
    }
    var app = MEET_APP[m.app] || m.app || '会议';
    var since = Number(m.since_s);
    var sinceTxt = isFinite(since) && since >= 0
      ? (since >= 60 ? Math.floor(since / 60) + ' 分 ' + Math.round(since % 60) + ' 秒' : Math.round(since) + ' 秒')
      : '';
    var src = m.source === 'process' ? '按进程识别' : (m.source ? '按' + m.source : '');
    return '<div class="pet-meet is-on"><span class="pet-dot warn"></span>' +
      '<div><b>' + esc(app) + ' · 已监听' + (sinceTxt ? ' ' + esc(sinceTxt) : '') + '</b>' +
      '<span>' + esc([m.title, src].filter(Boolean).join(' · ') || '正在从回环取音') + '</span></div></div>';
  }

  // ---------------- 渲染：主列 ----------------
  function renderMain() {
    var d = S.draft || DEFAULTS;
    var st = S.state;
    // 没读到状态时把原因写在脸上：原来只显示「—」，看起来像桌宠没连上，
    // 实际可能是 401（token 不对）或服务端没起，两种处理完全不同。
    var statusTxt = st
      ? (STATUS_CN[st.status] || st.status)
      : (S.stateState === 'error'
        ? '读取失败' + (S.stateMsg ? '（' + S.stateMsg + '）' : '')
        : (S.stateState === 'loading' ? '读取中' : '—'));
    var live = S.health && S.health.ok;
    var listenTxt = d.listen_enabled ? '开' : '暂停';
    var ageTxt = st && st.age_s != null ? st.age_s + ' 秒前' : (st && st.stale ? '无新事件' : '—');

    var banner = '';
    if (S.settingsState === 'missing') {
      banner = '<div class="pet-banner"><span>!</span><div><b>设置接口还没上线</b>　下面是本地草稿，保存会失败。' +
        q('后端缺 GET / PUT /api/pet/settings（现在返回 ' + (S.settingsMsg || '401/404') +
          '），按 47 号文档实现后这条提示自动消失。') + '</div></div>';
    } else if (S.settingsState === 'error') {
      banner = '<div class="pet-banner"><span>!</span><div><b>设置接口还没上线</b>　下面是本地草稿，保存会失败。' +
        q('浏览器报跨域，是因为该路由不存在、404 响应不带 CORS 头；后端把路由做出来后自动恢复。') + '</div></div>';
    }

    var segLevels = LEVELS.map(function (o) {
      return '<button type="button" data-pet-level="' + o.k + '"' +
        (d.level_filter === o.k ? ' class="is-on"' : '') + ' title="' + esc(o.s) + '">' + esc(o.t) + '</button>';
    }).join('');

    var segSizes = SIZES.map(function (o) {
      return '<button type="button" data-pet-size="' + o.k + '"' +
        (Math.abs(d.ball_scale - o.k) < 1e-6 ? ' class="is-on"' : '') + '>' + o.px + 'px</button>';
    }).join('');

    elMain.innerHTML =
      '<div class="pg-head"><div class="pg-tag">DESKTOP PET</div>' +
      '<h2 class="pg-h">桌宠管理</h2>' +
      '<p class="pg-sub">玻璃球常驻桌面，这里管它的听、说、大小和授权。' +
      q('指令只走本机回环 ' + base() + '，画面与声音不上传。') + '</p></div>' +

      banner +

      '<div class="pet-card">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">RUNTIME</span>' +
      '<span class="pet-ct">运行状态</span></div>' +
      '<button class="pet-btn" type="button" data-pet="refresh">刷新</button></div>' +
      '<div class="pet-kpis">' +
      '<div class="pet-k"><span>当前状态</span><b' + (st && st.status === 'alert' ? ' class="is-bad"' : '') + '>' +
      esc(statusTxt) + '</b></div>' +
      '<div class="pet-k"><span>最后一条</span><b style="font-size:13px">' + esc(ageTxt) + '</b></div>' +
      '<div class="pet-k"><span>监听</span><b>' + listenTxt + '</b></div>' +
      '<div class="pet-k"><span>服务</span><b' + (live ? '' : ' class="is-bad"') + '>' +
      (S.healthState === 'loading' ? '检测中' : (live ? '在线 ' + (S.health.ms || 0) + 'ms' : '离线')) + '</b></div>' +
      '</div>' +
      (st && st.message
        ? '<div class="pet-it" style="margin-top:12px"><span class="pet-dot ' + esc(st.message_level || 'info') + '"></span>' +
          '<div class="pet-itx"><div class="pet-itm">' + esc(st.message) + '</div>' +
          '<div class="pet-itt">' + esc(st.status) + ' · ' + esc(st.message_level) + srcTag(st) + '</div></div></div>'
        : '') +
      meetBar(st) +
      '</div>' +

      '<div class="pet-card">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">LISTEN</span>' +
      '<span class="pet-ct">监听与触发</span></div>' +
      '<span class="pet-cs">改完立即生效</span></div>' +
      '<div class="pet-row"><div class="pet-rl"><div class="pet-rt">监听总开关</div>' +
      '<div class="pet-rd">关掉就不收音。' + q('等同托盘菜单的「暂停监听」：麦克风停止采集，已开的会话不受影响。') + '</div></div>' +
      '<button class="pet-sw' + (d.listen_enabled ? ' is-on' : '') + '" type="button" data-pet-listen aria-pressed="' +
      (d.listen_enabled ? 'true' : 'false') + '" aria-label="监听总开关"><i></i></button></div>' +
      '<div class="pet-row"><div class="pet-rl"><div class="pet-rt">会议门控</div>' +
      '<div class="pet-rd">关掉就一直听。' + q('默认只监听会议软件（腾讯会议 / QQ / 微信）。演示采媒体播放器或网页时，关掉它就不用再带 --no-meeting-gate 启动。') + '</div></div>' +
      '<button class="pet-sw' + (d.gate_enabled ? ' is-on' : '') + '" type="button" data-pet-gate aria-pressed="' +
      (d.gate_enabled ? 'true' : 'false') + '" aria-label="会议门控"><i></i></button></div>' +
      '<div class="pet-row"><div class="pet-rl"><div class="pet-rt">VAD 灵敏度</div>' +
      '<div class="pet-rd">越小越灵敏。' + q('min_speech_dbfs：低于这个能量判为静音。真人说话进不来就调小，环境噪声大就调大。') + '</div></div>' +
      '<div class="pet-slider"><input type="range" min="0.20" max="0.80" step="0.01" value="' + d.min_speech_dbfs +
      '" data-pet-vad aria-label="VAD 灵敏度"><span class="pet-num" id="petVadNum">' +
      Number(d.min_speech_dbfs).toFixed(2) + '</span></div></div>' +
      '<div class="pet-row"><div class="pet-rl"><div class="pet-rt">级别过滤</div>' +
      '<div class="pet-rd">不弹气泡，只留痕。' + q('低于所选级别的结论不弹气泡，但仍然记进 /api/pet/history。') + '</div></div>' +
      '<div class="pet-seg">' + segLevels + '</div></div>' +
      '</div>' +

      '<div class="pet-card">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">APPEARANCE</span>' +
      '<span class="pet-ct">外观</span></div></div>' +
      '<div class="pet-row"><div class="pet-rl"><div class="pet-rt">球大小</div>' +
      '<div class="pet-rd">三档，锁死。' + q('连续值前后端对不齐（球按整数像素绘制），所以只留 48 / 56 / 64 px，' +
        '对应 set_scale 0.75 / 0.875 / 1.0。') + '</div></div>' +
      '<div class="pet-seg">' + segSizes + '</div></div>' +
      '<div class="pet-bar">' +
      '<button class="pet-btn pet-btn-primary" type="button" data-pet="save"' +
      (dirty() ? '' : ' disabled') + '>保存</button>' +
      '<button class="pet-btn" type="button" data-pet="reset"' + (dirty() ? '' : ' disabled') + '>还原</button>' +
      '<span class="pet-note" id="petNote">' + (dirty() ? '有未保存的修改' : '与服务端一致') + '</span>' +
      q('保存落到 ' + SETTINGS_PATH + '；写完 pet_hub 立即重载，球不用重启。', true) +
      '</div></div>';
  }

  // ---------------- 渲染：右列 ----------------
  function renderSide() {
    var hist = S.hist || [];
    // silent=true：按级别过滤被压下的那一条 —— 记了，但球不弹气泡（1号 2026-12-09 14:10 的语义）。
    // 这里照常显示一行，末尾挂个「仅留痕」告诉用户"它其实没响"。
    var items = hist.length ? hist.map(function (it) {
      var tag = it.silent ? '<i class="pet-silent" title="低于所选级别：记进历史，但不弹气泡">仅留痕</i>' : '';
      return '<div class="pet-it"><span class="pet-dot ' + esc(it.message_level || 'info') + '"></span>' +
        '<div class="pet-itx"><div class="pet-itm">' + esc(it.message || '(无内容)') + '</div>' +
        '<div class="pet-itt">' + hhmmss(it.received_at) + ' · ' + esc(it.status || '') + srcTag(it) + tag + '</div></div></div>';
    }).join('') : '<div class="pet-empty">' +
      (S.histState === 'loading' ? '读取中…' : (S.histState === 'error' ? '读取失败' : '还没有播报记录')) + '</div>';

    // 三种状态分开说，别用「待确认」这种半截话：
    //   已授权  → 有 objection，可以撤销
    //   未授权  → 桌宠启动时会自己弹窗征求，页面没有「授权」按钮（授权动作在桌宠那边）
    //   未接入  → /api/pet/consent 没回话
    var granted = !!(S.consent && S.consent.granted);
    var consentTxt = S.consentState === 'live'
      ? (granted ? '已授权' : '未授权')
      : (S.consentState === 'loading' ? '检测中' : '未接入');

    // 撤销是破坏性动作：先问一句再动手，动完把结果留在卡里
    var consentBody;
    if (S.consentState !== 'live') {
      consentBody =
        '<div class="pet-rd">读不到 <code>/api/pet/consent</code>，是不是 ' + esc(base()) + ' 没起来？' +
        q('GET /api/pet/consent 应当返回 {granted, granted_at, scope, version}。') + '</div>';
    } else if (!granted) {
      consentBody =
        '<div class="pet-rd">没授权时桌宠不收音。点下面按钮当场同意，等同桌宠自己弹的那次窗。' +
        q('写 %LOCALAPPDATA%\\ShenYingGuard\\consent.json 的 mic 段，与「上传音视频」那份授权互不影响。', true) + '</div>' +
        '<div class="pet-bar">' +
        '<button class="pet-btn pet-btn-primary" type="button" data-pet="grant">同意授权</button>' +
        '</div>' +
        '<div class="pet-note' + (S.revokedJustNow ? ' is-ok' : '') + '" id="petConsentNote">' +
        (S.revokedJustNow ? '已撤销 · 下次收音前会重新征求同意' : '') + '</div>';
    } else if (S.confirmRevoke) {
      consentBody =
        '<div class="pet-rd">撤销后，桌宠下次收音前会重新弹窗征求同意，中途不再收音。</div>' +
        '<div class="pet-bar">' +
        '<button class="pet-btn pet-btn-danger" type="button" data-pet="revoke-yes">确认撤销</button>' +
        '<button class="pet-btn" type="button" data-pet="revoke-no">取消</button>' +
        '</div>' +
        '<div class="pet-note" id="petConsentNote"></div>';
    } else {
      consentBody =
        '<div class="pet-rd">撤销后，下次收音前会重新征求同意。' +
        q('删除 %LOCALAPPDATA%\\ShenYingGuard\\consent.json；只影响本机。', true) + '</div>' +
        '<div class="pet-bar"><button class="pet-btn pet-btn-danger" type="button" data-pet="revoke">撤销授权</button></div>' +
        (S.revokedJustNow ? '' : '');
    }

    elSide.innerHTML =
      '<div class="pet-card">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">ACTIONS</span>' +
      '<span class="pet-ct">快捷动作</span></div></div>' +
      '<div class="pet-actions">' +
      '<button class="pet-btn pet-btn-primary" type="button" data-pet="show">召唤桌宠</button>' +
      '<button class="pet-btn" type="button" data-pet="speak">让它播报一句</button>' +
      '<button class="pet-btn" type="button" data-pet="monitor">打开实时监控</button>' +
      '</div>' +
      '<div class="pet-note" id="petActNote">走 <code>/api/pet/event</code>，1 秒内响应</div>' +
      '</div>' +

      '<div class="pet-card" style="margin-top:16px">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">CONSENT</span>' +
      '<span class="pet-ct">麦克风授权</span></div>' +
      '<span class="pet-cs">' + consentTxt + '</span></div>' +
      consentBody +
      '</div>' +

      // 连通性和播报记录平时用不上，收起来，点标题再展开
      '<details class="pet-card pet-more"' + (S.moreOpen ? ' open' : '') + '>' +
      '<summary class="pet-more-sum"><span>服务状态</span></summary>' +

      '<div class="pet-sub">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">CONNECTIVITY</span>' +
      '<span class="pet-ct">服务连通性</span></div>' +
      '<button class="pet-btn" type="button" data-pet="health">重测</button></div>' +
      '<div class="pet-kpis">' +
      '<div class="pet-k"><span>healthz</span><b' + (S.health && S.health.ok ? '' : ' class="is-bad"') + '>' +
      (S.healthState === 'loading' ? '…' : (S.health && S.health.ok ? 'OK' : '失败')) + '</b></div>' +
      '<div class="pet-k"><span>延迟</span><b>' + (S.health && S.health.ms != null ? S.health.ms + 'ms' : '—') + '</b></div>' +
      '<div class="pet-k"><span>版本</span><b style="font-size:13px">' +
      esc((S.health && S.health.data && S.health.data.version) || '—') + '</b></div>' +
      '<div class="pet-k"><span>会话</span><b>' +
      esc((S.health && S.health.data && S.health.data.sessions != null) ? S.health.data.sessions : '—') + '</b></div>' +
      '</div>' +
      '<div class="pet-path">' + esc(base()) + '</div>' +
      '</div>' +

      '<div class="pet-sub">' +
      '<div class="pet-ch"><div><span class="pet-eyebrow">RECENT</span>' +
      '<span class="pet-ct">最近播报</span></div>' +
      '<span class="pet-cs">' + (hist.length ? hist.length + ' 条' : '') + '</span></div>' +
      '<div class="pet-list">' + items + '</div>' +
      '</div>' +
      '</details>';
  }

  function render() {
    if (!elMain || !elSide) return;
    renderMain();
    renderSide();
  }

  // 轮询会整块重建 DOM：用户正在这块里操作（聚焦滑块/输入框）或这一段根本不在
  // 视口里时，先别刷——否则拖到一半的滑块会被换掉，拖动和键盘焦点一起断。
  function hotSpot() {
    var a = document.activeElement;
    if (!a || !a.matches || !secEl || !secEl.contains(a)) return false;
    return a.matches('input, textarea, select, [contenteditable="true"]');
  }
  function onScreen() {
    if (!secEl) return true;
    var r = secEl.getBoundingClientRect();
    var vh = window.innerHeight || document.documentElement.clientHeight;
    return r.bottom > 0 && r.top < vh;
  }

  // ---------------- 读 ----------------
  function loadHealth() {
    return req('GET', '/healthz', undefined, false).then(function (r) {
      S.health = r.ok ? r : { ok: false, status: r.status, ms: r.ms };
      S.healthState = r.ok ? 'live' : 'error';
    }).catch(function () {
      S.health = null; S.healthState = 'error';
    });
  }
  function loadState() {
    return req('GET', '/api/pet/state', undefined, true).then(function (r) {
      if (r.ok && r.data) { S.state = r.data; S.stateState = 'live'; S.stateMsg = ''; }
      else { S.stateState = 'error'; S.stateMsg = r.status ? 'HTTP ' + r.status : '返回空'; }
    }).catch(function (e) {
      S.stateState = 'error';
      S.stateMsg = (e && e.message) ? ('网络错误 ' + e.message) : '网络错误';
    });
  }
  function loadHist() {
    return req('GET', '/api/pet/history?n=8', undefined, true).then(function (r) {
      if (r.ok && r.data && r.data.items) { S.hist = r.data.items; S.histState = 'live'; }
      else { S.histState = 'error'; }
    }).catch(function () { S.histState = 'error'; });
  }
  function loadSettings() {
    return req('GET', '/api/pet/settings', undefined, false).then(function (r) {
      if (r.ok && r.data) {
        S.settings = Object.assign({}, DEFAULTS, r.data);
        S.draft = Object.assign({}, S.settings);
        S.settingsState = 'live';
        S.settingsMsg = '';
      } else if (r.status === 401 || r.status === 404 || r.status === 405) {
        S.settingsState = 'missing';
        S.settingsMsg = 'HTTP ' + r.status;
        S.settings = Object.assign({}, DEFAULTS);
        S.draft = Object.assign({}, DEFAULTS);
      } else {
        S.settingsState = 'error';
        S.settingsMsg = 'HTTP ' + r.status;
        S.settings = Object.assign({}, DEFAULTS);
        S.draft = Object.assign({}, DEFAULTS);
      }
    }).catch(function (e) {
      S.settingsState = 'error';
      S.settingsMsg = (e && e.name === 'TypeError')
        ? '请求被拦下（后端未启动，或没给 ' + location.origin + ' 放跨域）'
        : String((e && e.message) || e);
      S.settings = Object.assign({}, DEFAULTS);
      S.draft = Object.assign({}, DEFAULTS);
    });
  }
  function loadConsent() {
    return req('GET', '/api/pet/consent', undefined, true).then(function (r) {
      if (r.ok && r.data) { S.consent = r.data; S.consentState = 'live'; }
      else { S.consentState = 'missing'; }
    }).catch(function () { S.consentState = 'missing'; });
  }

  function loadAll() {
    S.healthState = 'loading'; S.stateState = 'loading'; S.histState = 'loading';
    return Promise.all([loadHealth(), loadState(), loadHist(), loadSettings(), loadConsent()])
      .then(function () { render(); });
  }

  // 客户端窗口 t+1.2 秒就出来了，服务端要到 t+8~10 秒才 LISTEN。
  // 早先这几秒的失败会被页面记住（离线/读不到授权），用户得自己点刷新。
  // 这里自己退避重试，连上就停。
  var retryTimer = 0;
  var retryLeft = 0;
  function retryUntilLive(maxTries) {
    retryLeft = maxTries || 40;
    if (retryTimer) return;
    retryTimer = setInterval(function () {
      var ok = S.stateState === 'live' && S.settingsState === 'live' && S.consentState === 'live';
      if (ok || retryLeft <= 0) {
        clearInterval(retryTimer);
        retryTimer = 0;
        return;
      }
      retryLeft = retryLeft - 1;
      loadAll();
    }, 2000);
  }

  // ---------------- 写 ----------------
  function save() {
    if (S.busy) return;
    S.busy = true;
    setNote('保存中…');
    var body = Object.assign({}, S.draft, { version: 1 });
    req('PUT', '/api/pet/settings', body, true).then(function (r) {
      S.busy = false;
      if (r.ok) {
        S.settings = Object.assign({}, body, (r.data || {}));
        S.draft = Object.assign({}, S.settings);
        render();
        setNote('已保存 · 球 3 秒内跟上', 'ok');
      } else if (r.status === 401 || r.status === 404 || r.status === 405) {
        S.settingsState = 'missing';
        S.settingsMsg = 'HTTP ' + r.status;
        render();
        setNote('保存失败：设置接口未接入（HTTP ' + r.status + '）', 'bad');
      } else {
        render();
        setNote('保存失败：HTTP ' + r.status, 'bad');
      }
    }).catch(function (e) {
      S.busy = false;
      render();
      setNote('保存失败：' + ((e && e.message) || e), 'bad');
    });
  }

  function fire(status, message, level, noteId, extra) {
    var note = noteId ? document.getElementById(noteId) : null;
    if (note) note.textContent = '发送中…';
    // 12-11：球被「隐藏悬浮球」藏起来后不再被普通事件顶出来，只有带 act=summon
    // 的这一条才算"召唤"（服务端把 body 原样存进 state，球那边据此判断）
    var body = { status: status, message: message, message_level: level };
    if (extra) for (var k in extra) body[k] = extra[k];
    req('POST', '/api/pet/event', body, true)
      .then(function (r) {
        if (note) note.textContent = r.ok ? '已送达 · 球会先亮再回落' : '失败：HTTP ' + r.status;
        return loadState();
      })
      .then(function () { render(); })
      .catch(function (e) { if (note) note.textContent = '失败：' + ((e && e.message) || e); });
  }

  // 授权：写 consent.json 的 mic 段。后端 POST /api/pet/consent 是 1号 那边
  // 新增的（原本只有 GET / DELETE），没上线就如实报 404，不假装成功。
  function grant() {
    var note = document.getElementById('petConsentNote');
    if (note) { note.textContent = '提交中…'; note.className = 'pet-note'; }
    req('POST', '/api/pet/consent', { scope: 'mic', version: '1' }, true).then(function (r) {
      if (r.ok) {
        S.consent = { granted: true, granted_at: (r.data && r.data.granted_at) || '', scope: 'mic', version: '1' };
        S.consentState = 'live';
        S.confirmRevoke = false;
        S.revokedJustNow = false;
        render();
        return;
      }
      if (note) {
        note.textContent = (r.status === 404 || r.status === 405)
          ? '授权失败：后端还没有 POST /api/pet/consent（HTTP ' + r.status + '）'
          : '授权失败：HTTP ' + r.status;
        note.className = 'pet-note is-bad';
      }
    }).catch(function (e) {
      if (note) {
        note.textContent = '授权失败：' + ((e && e.message) || e);
        note.className = 'pet-note is-bad';
      }
    });
  }

  function revoke() {
    // 第一步：先切到确认态，不发请求（破坏性动作不该一点就走）
    S.confirmRevoke = true;
    S.revokedJustNow = false;
    render();
  }

  function revokeYes() {
    var note = document.getElementById('petConsentNote');
    if (note) note.textContent = '撤销中…';
    req('DELETE', '/api/pet/consent', undefined, true).then(function (r) {
      if (r.ok) {
        S.consent = { granted: false };
        S.consentState = 'live';
        S.confirmRevoke = false;
        S.revokedJustNow = true;
        render();
        return;
      }
      if (note) {
        note.textContent = (r.status === 404 || r.status === 405)
          ? '撤销失败：后端还没有 DELETE /api/pet/consent（HTTP ' + r.status + '）'
          : '撤销失败：HTTP ' + r.status;
        note.className = 'pet-note is-bad';
      }
    }).catch(function (e) {
      if (note) {
        note.textContent = '撤销失败：' + ((e && e.message) || e);
        note.className = 'pet-note is-bad';
      }
    });
  }

  // ---------------- 事件 ----------------
  function bind() {
    document.addEventListener('click', function (e) {
      var t = e.target.closest
        ? e.target.closest('[data-pet],[data-pet-level],[data-pet-size],[data-pet-listen],[data-pet-gate]')
        : null;
      if (!t || !t.closest('.pet-root')) return;

      if (t.hasAttribute('data-pet-listen')) {
        S.draft.listen_enabled = !S.draft.listen_enabled;
        render(); return;
      }
      if (t.hasAttribute('data-pet-gate')) {
        S.draft.gate_enabled = !S.draft.gate_enabled;
        render(); return;
      }
      if (t.hasAttribute('data-pet-level')) {
        S.draft.level_filter = t.getAttribute('data-pet-level');
        render(); return;
      }
      if (t.hasAttribute('data-pet-size')) {
        S.draft.ball_scale = parseFloat(t.getAttribute('data-pet-size'));
        render(); return;
      }

      var act = t.getAttribute('data-pet');
      if (act === 'save') save();
      else if (act === 'reset') { S.draft = Object.assign({}, S.settings || DEFAULTS); render(); }
      else if (act === 'refresh') { loadAll(); retryUntilLive(40); }
      else if (act === 'health') { S.healthState = 'loading'; render(); loadHealth().then(render); }
      else if (act === 'show') fire('idle', '我在', 'info', 'petActNote', { act: 'summon' });
      else if (act === 'speak') fire('educate', '这段声音是合成的，先别转账', 'warn', 'petActNote', { act: 'speak' });
      else if (act === 'grant') grant();
      else if (act === 'revoke') revoke();
      else if (act === 'revoke-yes') revokeYes();
      else if (act === 'revoke-no') { S.confirmRevoke = false; render(); }
      else if (act === 'monitor') {
        var nav = document.querySelector('.m-item[data-label="实时监控"]');
        if (nav) nav.click();
      }
    });

    // 折叠卡的开合状态要记住，否则每 5 秒重渲染会把用户刚展开的又收回去
    document.addEventListener('toggle', function (e) {
      var t = e.target;
      if (t && t.classList && t.classList.contains('pet-more')) S.moreOpen = !!t.open;
    }, true);

    document.addEventListener('input', function (e) {
      if (!e.target || !e.target.hasAttribute || !e.target.hasAttribute('data-pet-vad')) return;
      var v = parseFloat(e.target.value);
      S.draft.min_speech_dbfs = Math.round(v * 100) / 100;
      var num = document.getElementById('petVadNum');
      if (num) num.textContent = S.draft.min_speech_dbfs.toFixed(2);
      var btn = document.querySelector('[data-pet="save"]');
      if (btn) btn.disabled = !dirty();
      var rst = document.querySelector('[data-pet="reset"]');
      if (rst) rst.disabled = !dirty();
      var bar = document.getElementById('petNote');
      if (bar) bar.textContent = dirty() ? '有未保存的修改' : '与服务端一致';
    });
  }

  // ---------------- 启动 ----------------
  function boot() {
    var sec = document.querySelector('.pgsec[data-label="桌宠管理"]');
    if (!sec) return false;
    secEl = sec;
    elMain = sec.querySelector('[data-pet-slot="main"]');
    elSide = sec.querySelector('[data-pet-slot="side"]');
    if (!elMain || !elSide) return false;
    if (elMain.getAttribute('data-pet-ready') === '1') return true;

    injectCss();
    bind();
    S.draft = Object.assign({}, DEFAULTS);
    render();
    loadAll();
    retryUntilLive(40);
    setInterval(function () {
      if (hotSpot() || !onScreen()) return;
      loadState().then(render);
    }, POLL_MS);
    elMain.setAttribute('data-pet-ready', '1');
    return true;
  }

  if (!boot()) {
    document.addEventListener('DOMContentLoaded', boot);
    setTimeout(boot, 400);
  }
})();
