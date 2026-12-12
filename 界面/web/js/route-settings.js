/* 路由 + 设置面板（5号） —— 只做壳内切换，不改动既有登录/外壳逻辑
 * 目标（2号 2026-12-06 21:45 交付清单）：
 *   ① 五个菜单项点了有反应（工作台 / 实时监控 / 检测统计 / 历史回看 / 防骗知识库）
 *   ② 底部齿轮 = 「连接设置」入口，点开设置面板
 *   ③ 设置写 localStorage.dg_cfg，外壳重启后仍在
 */
(function () {
  'use strict';
  var KEY = 'dg_cfg';

  // 动态拉进来的三个驱动脚本（home-bind / stats-bind / pet-settings）带一个时间戳，
  // 否则 Electron 会拿缓存里的旧版本：改完代码刷新页面看不出变化，很容易被当成没生效。
  var ASSET_VER = String(Date.now());

  function cfg() {
    try { return JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { return {}; }
  }
  function saveCfg(o) {
    try { localStorage.setItem(KEY, JSON.stringify(o)); } catch (e) {}
  }

  // 壳（Electron）用 file:// 加载页面时没有"同源后端"，main.js 会把后端地址
  // 通过 ?api= 带进来。这里第一时间落成 dg_cfg.svc，后面所有读 cfg().svc 的地方
  // （监控台 base 注入、设置面板、连通性探测）第一帧就是对的，不需要二次注入或 reload。
  (function seedApiFromQuery() {
    try {
      var q = new URLSearchParams(location.search).get('api');
      if (!q) return;
      var url = String(q).trim().split('#')[0].split('?')[0].replace(/\/+$/, '');
      if (!/^https?:\/\//i.test(url)) return;
      var c = cfg();
      if (String(c.svc || '').trim() !== url) { c.svc = url; saveCfg(c); }
      // 老版本把整条 location.href 存进来了（带 ?bg=desktop），顺手修掉
      var cur = String(cfg().svc || '');
      if (/[?#]/.test(cur)) {
        var fixed = { }; var o = cfg();
        for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) fixed[k] = o[k];
        fixed.svc = cur.split('#')[0].split('?')[0].replace(/\/+$/, '');
        saveCfg(fixed);
      }
    } catch (e) {}
  })();

  // ---------- 设置面板 ----------
  var style = document.createElement('style');
  style.textContent = [
    '#setMask{position:fixed;inset:0;background:rgba(0,0,0,.28);backdrop-filter:blur(2px);',
    '  display:none;align-items:center;justify-content:center;z-index:9000}',
    '#setMask.on{display:flex}',
    '#setCard{width:380px;max-width:calc(100vw - 64px);background:#FDFCFA;border-radius:22px;',
    '  border:1px solid rgba(0,0,0,.08);box-shadow:0 18px 48px rgba(15,23,42,.18),0 2px 6px rgba(15,23,42,.06);',
    '  padding:26px 26px 20px;font-family:inherit;color:#111}',
    '#setCard h3{margin:0 0 4px;font-size:18px;font-weight:600;letter-spacing:.01em}',
    '#setCard p.sub{margin:0 0 18px;font-size:12.5px;line-height:1.6;color:rgba(0,0,0,.5)}',
    '#setCard label{display:block;font-size:12px;color:rgba(0,0,0,.55);margin:14px 0 6px}',
    '#setCard input[type=text]{width:100%;box-sizing:border-box;height:40px;padding:0 12px;',
    '  border:1px solid rgba(0,0,0,.12);border-radius:10px;background:#fff;font-size:13px;color:#111;outline:none}',
    '#setCard input[type=text]:focus{border-color:rgba(10,132,255,.55);box-shadow:0 0 0 3px rgba(10,132,255,.12)}',
    '#setCard .row{display:flex;align-items:center;justify-content:space-between;margin-top:16px;font-size:13px}',
    '#setCard .row small{color:rgba(0,0,0,.45);font-size:11.5px}',
    '#setCard .act{display:flex;gap:10px;margin-top:22px}',
    '#setCard .act button{flex:1;height:40px;border-radius:10px;font-size:13.5px;cursor:pointer;border:1px solid transparent}',
    '#setCancel{background:#F1EFEA;color:#333}',
    '#setSave{background:#1D3D34;color:#fff}',
    '#setSave:hover{background:#17322a}',
    '#setHint{margin:12px 0 0;font-size:11.5px;color:#0F5F58;min-height:16px}'
  ].join('');
  document.head.appendChild(style);

  var mask = document.createElement('div');
  mask.id = 'setMask';
  mask.innerHTML =
    '<div id="setCard" role="dialog" aria-modal="true" aria-label="连接设置">' +
    '<h3>连接设置</h3>' +
    '<p class="sub">配置鉴真服务与演示数据。只作用于本机浏览器，不上传。</p>' +
    '<label>服务地址</label>' +
    '<input id="setSvc" type="text" placeholder="http://127.0.0.1:8000" spellcheck="false">' +
    '<div class="row"><span>演示数据<small>（本机模拟帧）</small></span>' +
    '<input id="setDemo" type="checkbox"></div>' +
    '<div class="act"><button id="setCancel" type="button">取消</button>' +
    '<button id="setSave" type="button">保存</button></div>' +
    '<p id="setHint"></p>' +
    '</div>';
  document.body.appendChild(mask);

  function openSet() {
    var c = cfg();
    document.getElementById('setSvc').value = c.svc || 'http://127.0.0.1:8000';
    document.getElementById('setDemo').checked = c.demo !== false;
    document.getElementById('setHint').textContent = '';
    mask.classList.add('on');
  }
  function closeSet() { mask.classList.remove('on'); }

  mask.addEventListener('click', function (e) {
    if (e.target === mask) closeSet();
  });
  document.getElementById('setCancel').addEventListener('click', closeSet);
  document.getElementById('setSave').addEventListener('click', function () {
    var c = cfg();
    c.svc = document.getElementById('setSvc').value.trim() || 'http://127.0.0.1:8000';
    c.demo = document.getElementById('setDemo').checked;
    saveCfg(c);
    document.getElementById('setHint').textContent = '已保存到本机（重启外壳后仍生效）';
    setTimeout(closeSet, 700);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && mask.classList.contains('on')) closeSet();
  });

  // ---------- 菜单 → paneA/paneB 切换（保留两栏骨架） ----------
  var stage = document.getElementById('stage');
  var nav = document.getElementById('menu');
  if (!stage || !nav) return;
  var paneA = document.getElementById('paneA');
  var paneB = document.getElementById('paneB');
  if (!paneA || !paneB) return;


  var PET = '<div class="sc-pet">' +
    '<button class="sc-btn" type="button" data-pet="show">召唤桌宠</button>' +
    '<button class="sc-btn" type="button" data-pet="speak">让它播报一句</button>' +
    '<button class="sc-btn sc-btn-ghost" type="button" data-pet="monitor">打开实时监控</button>' +
    '</div>';

  function stat(label, val, kind) {
    var barCls = kind === 'danger' ? ' sc-bar-danger' : (kind === 'mute' ? ' sc-bar-mute' : '');
    var numCls = kind === 'danger' ? ' class="sc-danger"' : '';
    return '<div class="sc-k"><div class="sc-row"><span class="sc-t">' + label + '</span>' +
      '<b' + numCls + '>' + val + '</b></div>' +
      '<span class="sc-bar' + barCls + '"><span></span><span></span><span></span><span></span><span></span></span></div>';
  }
  function recent(title, empty) {
    return '<div class="sc-recent"><div class="sc-rh"><span>' + title + '</span>' +
      '<span class="sc-all">全部</span></div><div class="sc-empty">' + empty + '</div></div>';
  }

  // 实时监控 / 检测统计 / 历史回看 / 防骗知识库 的 DOM 来自 index.html 的 <template>，
  // 不再各写一份占位版；模板缺失时 ORDER.forEach 会给一句兜底文案。
  // 桌宠管理在下面单独挂两个 pet-root 挂载点。
  var PANES = {};

  var HASH = { '#/monitor': '实时监控', '#/stats': '检测统计', '#/history': '历史回看', '#/kb': '防骗知识库', '#/home': '首页', '#/pet': '桌宠管理' };

  // ===== 长文档：六段纵向排列，滚动交给 #stage =====
  var HOME_LABEL = '首页';
  var ORDER = [HOME_LABEL, '实时监控', '检测统计', '历史回看', '防骗知识库', '桌宠管理'];

  // 这几段不再用占位版，直接搬监控台的真页面：DOM 来自 index.html 里的 <template>
  // 顺序跟 ORDER 一致：实时监控 → 检测统计 → 历史回看 → 防骗知识库
  var MON_TPL = {
    '实时监控': ['tplLiveMonitor', 'monLive'],
    '检测统计': ['tplMonStats', 'monStats'],
    '历史回看': ['tplMonHistory', 'monHistory'],
    '防骗知识库': ['tplMonQa', 'monQa']
  };

  // 桌宠管理：页面由 pet-settings.js 整段渲染（左列设置 / 右列状态与授权），
  // 这里只留两个挂载点，模板缺失时也不会白屏。
  PANES['桌宠管理'] = {
    a: '<div class="pet-root" data-pet-slot="main"></div>',
    b: '<div class="pet-root" data-pet-slot="side"></div>'
  };

  var HOME_A = paneA.innerHTML;
  var HOME_B = paneB.innerHTML;

  var pages = document.createElement('div');
  pages.id = 'pages';

  ORDER.forEach(function (lbl) {
    var mon = MON_TPL[lbl];
    var tplMon = mon ? document.getElementById(mon[0]) : null;
    var hasTpl = !!(mon && tplMon && tplMon.content);
    var src = (lbl === HOME_LABEL) ? { a: HOME_A, b: HOME_B } : PANES[lbl];
    // 既没模板也没挂载点：给一句兜底，别留白屏
    if (!hasTpl && !src) src = { a: '<h2 class="pg-h">' + lbl + '</h2>' +
                                    '<p class="pg-sub">这一段还没接上。</p>', b: '' };
    var sec = document.createElement('section');
    sec.className = 'pgsec';
    sec.setAttribute('data-label', lbl);

    if (hasTpl) {
      // 单列铺满，DOM 整段来自模板
      sec.className = 'pgsec pgsec-wide';
      sec.innerHTML = '<div class="pgcol pgcol-live"></div>';
      sec.querySelector('.pgcol-live').appendChild(tplMon.content.cloneNode(true));
    } else {
      // 模板缺失时退回占位版，不留白屏
      sec.innerHTML = '<div class="pgcol pgcol-a">' + src.a + '</div>' +
                      '<div class="pgcol pgcol-b">' + src.b + '</div>';
      // 桌宠页比其它段吃宽度：整段外扩，右栏给到 380px
      if (lbl === '桌宠管理') sec.className = 'pgsec pgsec-pet';
    }
    if (lbl !== '桌宠管理') {
      var _pet = sec.querySelector('.sc-pet');
      if (_pet) _pet.remove();
    }
    if (lbl === HOME_LABEL) {
      var hp = sec.querySelector('.hp');
      if (hp) {
        var h1 = hp.querySelector('.hp-h');
        if (h1) h1.innerHTML = h1.innerHTML.replace(/，/g, '').replace(/。/g, '');
        var cta = document.createElement('div');
        cta.className = 'hp-cta';
        cta.innerHTML = '<button type="button" data-goto="实时监控">进入实时监控</button>' +
                        '<span>画面与声音只在本机回环</span>';
        hp.appendChild(cta);
      }
    }
    pages.appendChild(sec);
  });

  stage.appendChild(pages);
  paneA.innerHTML = '';
  paneB.innerHTML = '';

  // 首页侧栏四个格子：接 /api/stats + /api/sessions（2号 12-09 10:25 的 G4）
  if (document.querySelector('[data-label="首页"] .pgcol-b .sc') && !document.getElementById('homeBind')) {
    var _hmJs = document.createElement('script');
    _hmJs.id = 'homeBind';
    _hmJs.src = 'js/home-bind.js?v=' + ASSET_VER;
    _hmJs.async = true;
    document.body.appendChild(_hmJs);
  }

  // 检测统计：把 /api/stats 的结果渲染进 #statsMount（1号 18:30 交付的接口）
  if (document.getElementById('monStats') && !document.getElementById('statsBind')) {
    var _stJs = document.createElement('script');
    _stJs.id = 'statsBind';
    _stJs.src = 'js/stats-bind.js?v=' + ASSET_VER;
    _stJs.async = true;
    document.body.appendChild(_stJs);
  }

  // 桌宠管理页的驱动脚本：挂载点就位后再拉起，只拉一次
  if (document.querySelector('[data-pet-slot="main"]') && !document.getElementById('petBoot')) {
    var _petJs = document.createElement('script');
    _petJs.id = 'petBoot';
    _petJs.src = 'js/pet-settings.js?v=' + ASSET_VER;
    _petJs.async = true;
    document.body.appendChild(_petJs);
  }

  // 监控台四段的驱动脚本：DOM 就位后再拉起，只拉一次
  var _monHost = ['monLive', 'monStats', 'monHistory', 'monQa'].some(function (id) {
    return !!document.getElementById(id);
  });
  if (_monHost && !document.getElementById('monLiveBoot')) {
    // 监控台默认拿 location.origin 当接口地址（它原本和 API 同源），
    // 但外壳是静态服务（8011），照原样会把 /api/* 打到静态服务器上 → 404。
    // 这里在它初始化前把 base 补成后端地址，只在为空时补，用户自己设过就不动。
    try {
      var MON_CFG_KEY = 'sv02.console.cfg.v1';
      var monCfg = {};
      try { monCfg = JSON.parse(localStorage.getItem(MON_CFG_KEY) || '{}') || {}; } catch (e) { monCfg = {}; }
      if (!monCfg.base || !String(monCfg.base).trim()) {
        // 只留 origin：老版本可能把 ?bg=desktop 一起存进来，会传染给监控台的 base
        var svc = String(cfg().svc || '').trim().split('#')[0].split('?')[0].replace(/\/+$/, '')
          || 'http://127.0.0.1:8000';
        monCfg.base = svc;
        localStorage.setItem(MON_CFG_KEY, JSON.stringify(monCfg));
      }
    } catch (e) {}

    var _mon = document.createElement('script');
    _mon.id = 'monLiveBoot';
    _mon.src = 'monitor-live.js?v=20261212-1854';   // 带上版本，否则改完前端壳里还是旧脚本
    _mon.async = true;
    // 监控台的 canvas 尺寸靠 window resize 事件重算，脚本读完后补一次，
    // 否则趋势图会停在默认的 700px 宽，跟外壳里的实际宽度对不上
    _mon.addEventListener('load', function () {
      var _kick = function () { window.dispatchEvent(new Event('resize')); };
      requestAnimationFrame(_kick);
      setTimeout(_kick, 400);
    });
    document.body.appendChild(_mon);
  }

  // 页面上只留一句话，长的说明挂到圈问号里（hover 才展开）
  var COPY = {
    monLive: {
      sub: '只读服务端结论，画面走本机回环。',
      tip: '页面不参与阈值判定；点「开始检测」才把当前帧上行给服务端，平时帧不出机器。判定疑似 AI 合成后自动触发下方活体核验。'
    },
    monStats: {
      // monitor.html 里叫「检测统计数据」，外壳里短一点更稳；标题也走 COPY，
      // 否则每次重建模板都会被冲回长名字（2026-12-09 踩过两次）。
      title: '检测统计',
      sub: '只读 /api/stats 的账本聚合。',
      tip: '口径由后端定：对外只算 3 票确认后的 high；首警时延 first_alarm_ms 没有样本时显示「—」，页面不填 0、也不给演示数字。'
    },
    monHistory: {
      sub: '最近 10 个已结束会话。',
      tip: '来自 /api/sessions.recent，只有统计量，不含逐帧分数；连帧曲线要读实时流 /ws/view。'
    },
    monQa: {
      title: '防骗知识问答',
      sub: '本地知识库检索 + 本地模型作答。',
      tip: '本地 4227 张卡（215 知识卡 + 12 种子卡 + 4000 扩展卡 + 52 条法规原文），每条回答标出处，并给出一键填入的相关搜索。'
    }
  };

  function escT(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function polishCopy() {
    Object.keys(COPY).forEach(function (id) {
      var host = document.getElementById(id);
      if (!host) return;
      // 标题也归 COPY 管：模板是从 monitor.html 生成的，重建会把人工改过的
      // 标题冲回去（「检测统计数据」/「防骗卫士 · 防骗知识问答」）。
      var ttl = host.querySelector('.view-title');
      if (ttl && COPY[id].title && ttl.getAttribute('data-polished') !== '1') {
        ttl.textContent = COPY[id].title;
        ttl.setAttribute('data-polished', '1');
      }
      var sub = host.querySelector('.view-sub');
      if (!sub || sub.getAttribute('data-polished') === '1') return;
      sub.setAttribute('data-polished', '1');
      sub.innerHTML = escT(COPY[id].sub) +
        '<span class="dg-q" tabindex="0" data-tip="' + escT(COPY[id].tip) + '">?</span>';
    });
  }

  function secOf(label) {
    return pages.querySelector('.pgsec[data-label="' + label + '"]');
  }

  // 实时监控：四段默认只展开第一段，其余收成一行标题，点一下才铺开
  function initLiveFolds() {
    var live = document.getElementById('monLive');
    if (!live || live.getAttribute('data-folds') === '1') return;
    live.setAttribute('data-folds', '1');

    Array.prototype.forEach.call(live.querySelectorAll('.lm-head'), function (head) {
      var eyebrow = head.querySelector('i');
      var m = (eyebrow ? eyebrow.textContent : '').match(/(\d+)/);
      var idx = m ? String(parseInt(m[1], 10)) : '1';   // "SECTION 01" → "1"
      head.setAttribute('data-fold', idx);
      head.setAttribute('role', 'button');
      head.setAttribute('tabindex', '0');

      var caret = document.createElement('span');
      caret.className = 'lm-caret';
      head.appendChild(caret);

      var open = (idx === '1');           // 第一段（实时画面）默认开着
      head.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (!open) live.classList.add('lm-fold-' + idx);

      function toggle() {
        var folded = live.classList.toggle('lm-fold-' + idx);
        head.setAttribute('aria-expanded', folded ? 'false' : 'true');
      }
      head.addEventListener('click', toggle);
      head.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); }
      });
    });

    // 活体核验只收主体，标题留着（它没有 lm-head）
    var lx = live.querySelector('#lxPanel');
    if (lx && !lx.getAttribute('data-fold-ready')) {
      var lxh = lx.querySelector('.lx-panel-hd');
      lx.setAttribute('data-fold-ready', '1');
      live.classList.add('lm-fold-5');
      if (lxh) {
        lxh.setAttribute('role', 'button');
        lxh.setAttribute('tabindex', '0');
        lxh.setAttribute('aria-expanded', 'false');
        var toggleLx = function () {
          var folded = live.classList.toggle('lm-fold-5');
          lxh.setAttribute('aria-expanded', folded ? 'false' : 'true');
        };
        lxh.addEventListener('click', function (e) {
          if (e.target.closest('button, a')) return;
          toggleLx();
        });
        lxh.addEventListener('keydown', function (e) {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleLx(); }
        });
      }
    }
  }

  // ---- 滚动动画：菜单跳转滑行 + 滚轮平滑 ----
  // 外壳给 #stage 设了 scroll-behavior:smooth，会和这里的逐帧赋值打架
  // （每次赋值都被浏览器再平滑一次，最后一次直接封顶，看起来就是"瞬移"）。
  // 缓动改由本脚本负责，这里把浏览器的自动平滑关掉。
  try { stage.style.setProperty('scroll-behavior', 'auto', 'important'); } catch (e) {}
  var glideRaf = 0, wheelRaf = 0, wheelTarget = null;
  // 跳转滑行期间锁住菜单高亮：不然中线段落会一路"点亮"过去，看着像指示线在乱跳
  var spyLock = false;
  function maxTop() { return Math.max(0, stage.scrollHeight - stage.clientHeight); }
  function reduceMotion() {
    try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
  }
  function stopGlide() {
    if (glideRaf) { cancelAnimationFrame(glideRaf); glideRaf = 0; }
    wheelTarget = null;
    if (wheelRaf) { cancelAnimationFrame(wheelRaf); wheelRaf = 0; }
    spyLock = false;   // 被打断就立刻交还给滚动监听
  }
  function easeInOut(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
  function glideTo(top) {
    stopGlide();
    spyLock = true;    // 滑行结束前不让滚动监听改高亮，指示线只停在目标项上
    var from = stage.scrollTop;
    var to = Math.max(0, Math.min(maxTop(), top));
    var dist = to - from;
    if (Math.abs(dist) < 1) { stage.scrollTop = to; spyLock = false; return; }
    var t0 = performance.now();
    var dur = reduceMotion() ? 180 : Math.min(900, 340 + Math.abs(dist) * 0.30);
    (function step(now) {
      var p = Math.min(1, (now - t0) / dur);
      stage.scrollTop = from + dist * easeInOut(p);
      if (p < 1) {
        glideRaf = requestAnimationFrame(step);
      } else {
        glideRaf = 0;
        spyLock = false;
      }
    })(t0);
  }
  // 段内有自己的滚动条（问答记录、抽屉等）时，滚轮交给它们
  function innerScroller(el) {
    while (el && el !== stage) {
      var st;
      try { st = getComputedStyle(el); } catch (e) { return false; }
      if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 2) return true;
      el = el.parentElement;
    }
    return false;
  }
  stage.addEventListener('wheel', function (e) {
    if (e.ctrlKey || e.defaultPrevented) return;
    if (stage.scrollHeight <= stage.clientHeight + 4) return;
    if (innerScroller(e.target)) return;
    var unit = e.deltaMode === 1 ? 16 : (e.deltaMode === 2 ? stage.clientHeight : 1);
    var dy = e.deltaY * unit;
    if (!dy) return;
    e.preventDefault();
    if (glideRaf) { cancelAnimationFrame(glideRaf); glideRaf = 0; }
    spyLock = false;   // 用户自己滚了，高亮重新跟着走
    if (wheelTarget == null) wheelTarget = stage.scrollTop;
    wheelTarget = Math.max(0, Math.min(maxTop(), wheelTarget + dy));
    if (!wheelRaf) { wheelRaf = 1; wheelStep(); }
  }, { passive: false });
  function wheelStep() {
    if (wheelTarget == null) { wheelRaf = 0; return; }
    var cur = stage.scrollTop, diff = wheelTarget - cur;
    if (Math.abs(diff) < 0.8) { stage.scrollTop = wheelTarget; wheelTarget = null; wheelRaf = 0; return; }
    stage.scrollTop = cur + diff * 0.22;
    wheelRaf = requestAnimationFrame(wheelStep);
  }
  ['touchstart', 'pointerdown', 'keydown'].forEach(function (ev) {
    stage.addEventListener(ev, stopGlide, { passive: true });
  });

  function scrollToSec(label, smooth) {
    var sec = secOf(label);
    if (!sec) return;
    var sc = document.scrollingElement || document.documentElement;
    var canStage = stage.scrollHeight > stage.clientHeight + 4;

    if (canStage) {
      var top = sec.getBoundingClientRect().top - stage.getBoundingClientRect().top + stage.scrollTop;
      top = Math.max(0, top);
      if (smooth) glideTo(top); else { stopGlide(); stage.scrollTop = top; }
      return;
    }
    var y = sec.getBoundingClientRect().top + sc.scrollTop;
    sc.scrollTo({ top: Math.max(0, y), behavior: smooth ? 'smooth' : 'auto' });
  }

  // 桌宠三键只保留在「桌宠管理」段
  function stripPet() {
    var secs = pages.querySelectorAll('.pgsec');
    for (var i = 0; i < secs.length; i++) {
      if (secs[i].getAttribute('data-label') === '桌宠管理') continue;
      var box = secs[i].querySelector('.sc-pet');
      if (box) box.remove();
    }
  }

  function markOn(btn) {
    var items = nav.querySelectorAll('.m-item');
    for (var i = 0; i < items.length; i++) items[i].classList.remove('is-on');
    if (btn) btn.classList.add('is-on');
  }

  function activate(btn, smooth) {
    var label = btn.getAttribute('data-label') || '';
    if (label === '设置') { openSet(); return; }
    markOn(btn);
    scrollToSec(label, smooth);
    stripPet();
  }

  // 滚动时菜单高亮跟随
  var ticking = false;
  stage.addEventListener('scroll', function () {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(function () {
      ticking = false;
      if (spyLock) return;   // 跳转滑行中：保持目标项高亮，别跟着中间段落来回跳
      var secs = pages.querySelectorAll('.pgsec');
      if (!secs.length) return;
      var stageRect = stage.getBoundingClientRect();
      // 判定线放在屏幕中线：下一段的开头越过半屏就切高亮，不用等它顶到最上面
      var top = stage.scrollTop + stage.clientHeight * 0.5;
      // 滚到底部时末段必然在视口内，强制高亮末段：避免末段矮于视口时其 offsetTop 不可达，
      // 导致 spy 把高亮错停在上一段（例如点「桌宠管理」却亮在「防骗知识库」）。
      var atBottom = stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 2;
      var cur = secs[0];
      if (atBottom) {
        cur = secs[secs.length - 1];
      } else {
        for (var i = 0; i < secs.length; i++) {
          var sTop = secs[i].getBoundingClientRect().top - stageRect.top + stage.scrollTop;
          if (sTop <= top) cur = secs[i];
        }
      }
      var lb = cur.getAttribute('data-label');
      var nb = nav.querySelector('.m-item[data-label="' + lb + '"]');
      if (nb && !nb.classList.contains('is-on')) markOn(nb);
    });
  }, { passive: true });

  nav.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('.m-item') : null;
    if (btn && nav.contains(btn)) activate(btn, true);
  });

  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('[data-open-settings], .js-conn-settings')) { openSet(); return; }
    var g = t.closest('[data-goto]');
    if (g) {
      var lb = g.getAttribute('data-goto');
      var nb = nav.querySelector('.m-item[data-label="' + lb + '"]');
      if (nb) activate(nb, true);
    }
  });

  function fromHash() {
    var h = location.hash;
    try {
      var g = new URLSearchParams(location.search).get('g');
      if (g) h = '#/' + g;
    } catch (e) {}

    var label = HASH[h];
    if (!label) return false;
    // 已经在这一段就别再跳一次：初次进入时 setTimeout 和 load 会各调一次，
    // 重复 activate 会把开场滑行动画重启。
    var on = nav.querySelector('.m-item.is-on');
    if (on && on.getAttribute('data-label') === label) return true;
    var btn = nav.querySelector('.m-item[data-label="' + label + '"]');
    if (btn) activate(btn, false);
    return true;
  }
  window.addEventListener('hashchange', fromHash);
  setTimeout(fromHash, 220); window.addEventListener('load', function () { setTimeout(fromHash, 220); });


  // 强制 #stage 成为固定高度滚动容器（CSS 的 max-height 在部分嵌套布局里算不准）
  // 桌宠菜单项：空壳补图标（若 HTML 里缺 data-label / svg）
  (function ensurePetItem() {
    var items = nav.querySelectorAll('.m-item');
    var pet = nav.querySelector('.m-item[data-label="桌宠管理"]');
    if (!pet && items.length) {
      for (var i = 0; i < items.length; i++) {
        if (!items[i].getAttribute('data-label') && items[i] !== items[0]) { pet = items[i]; break; }
      }
    }
    if (!pet) return;
    pet.setAttribute('data-label', '桌宠管理');
    if (!pet.querySelector('svg')) {
      pet.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
        'stroke-linecap="round" stroke-linejoin="round">' +
        '<circle cx="6.6" cy="9.2" r="1.5"/><circle cx="12" cy="6.6" r="1.5"/><circle cx="17.4" cy="9.2" r="1.5"/>' +
        '<path d="M8.6 15.2c0-1.9 1.5-3.3 3.4-3.3s3.4 1.4 3.4 3.3c0 1.5-1.1 2.5-3.4 2.5s-3.4-1-3.4-2.5z"/></svg>';
    }
  })();

  var sline = document.getElementById('sline');
  function syncSline() {
    if (!sline) return;
    var bar = sline.firstElementChild;
    if (!bar) return;
    var max = stage.scrollHeight - stage.clientHeight;
    var p = max > 4 ? stage.scrollTop / max : 0;
    bar.style.width = (p * 100).toFixed(2) + '%';
  }
  stage.addEventListener('scroll', syncSline, { passive: true });

  var topmask = document.getElementById('topmask');
  function fitStage() {
    try {
      // 把 #stage 可视高度写入 CSS 变量，供 .pgsec{min-height:var(--stage-h)} 让每段占满一屏，
      // 从而任何窗口大小下都不会在当前页看到下一页的内容。
      if (stage.clientHeight > 0) stage.style.setProperty('--stage-h', stage.clientHeight + 'px');
      var dl = document.getElementById('dline');
      var lineBottom = dl ? dl.getBoundingClientRect().bottom : 0;
      var stTop = stage.getBoundingClientRect().top - (parseFloat(stage.style.marginTop) || 0);
      var pad = Math.max(0, Math.round(lineBottom - stTop));
      /* ㊱ 3 号层 = 菜单上沿到菜单下沿，左贴 .spacer-col */
      var tb = document.getElementById('topbar');
      var menuEl = document.getElementById('menu');
      if (tb && menuEl) {
        var rm = menuEl.getBoundingClientRect();
        var spEl = document.querySelector('.spacer-col');
        var fr = 10;
        try {
          var fv = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--frame'));
          if (!isNaN(fv) && fv > 0) { fr = fv; }
        } catch (e2) {}
        var lx = spEl ? spEl.getBoundingClientRect().right : (rm.right + fr);
        tb.style.setProperty('left', Math.round(lx) + 'px', 'important');
        tb.style.setProperty('right', Math.round(fr) + 'px', 'important');
        tb.style.setProperty('width', 'auto', 'important');
      }
      // 胶囊归位：贴 topbar 顶沿内 1 边框距（上/右各 1 边框距）
      try {
        var wc = document.getElementById('winctl');
        var wc2 = document.getElementById('winctl2');
        if (wc && wc2 && stage) {
          wc.style.setProperty('top', Math.round(fr) + 'px', 'important');
          wc.style.setProperty('right', Math.round(fr) + 'px', 'important');
          wc.style.setProperty('bottom', 'auto', 'important');
          var wcw = Math.round(wc.getBoundingClientRect().width) || 88;
          wc2.style.setProperty('top', Math.round(fr) + 'px', 'important');
          wc2.style.setProperty('right', Math.round(fr + wcw + fr + 7) + 'px', 'important');
          wc2.style.setProperty('bottom', 'auto', 'important');
        }
      } catch (e3) {}
      if (topmask) { var rb = stage.getBoundingClientRect(); var dTop = Math.round(rb.top); var dH = Math.round(window.innerHeight * 0.10) + 8; topmask.style.left = Math.round(rb.left) + 'px'; topmask.style.width = Math.round(rb.width) + 'px'; topmask.style.top = dTop + 'px'; topmask.style.height = Math.max(0, dH - dTop + dTop) + 'px'; }
      stage.style.maxHeight = 'none';
      stage.style.overflowY = 'auto';
      // 抽屉几何：贴着 topbar 的高度做一块圆角浮层，别顶出内容板
      try {
        var tbD = document.getElementById('topbar');
        if (tbD) {
          var tbDR = tbD.getBoundingClientRect();
          var rootS = document.documentElement.style;
          rootS.setProperty('--drawer-top', Math.round(tbDR.top) + 'px');
          rootS.setProperty('--drawer-h', Math.round(tbDR.height) + 'px');
        }
      } catch (eD) {}
      // 底部进度条：比原来（视口宽 76%）长 70px，并以 topbar 为基准左右居中
      if (sline) {
        var tbEl = document.getElementById('topbar');
        var tbR = tbEl ? tbEl.getBoundingClientRect() : null;
        var barW = Math.round(window.innerWidth * 0.76 + 70);
        var cx = tbR ? (tbR.left + tbR.width / 2) : window.innerWidth / 2;
        sline.style.width = barW + 'px';
        sline.style.left = Math.round(cx - barW / 2) + 'px';
        sline.style.right = 'auto';
      }
    } catch (e) {}
    syncSline();
  }

  fitStage();
  window.addEventListener('resize', fitStage);
  setTimeout(function () { fitStage(); syncSline(); }, 200);

  // 提示条原本长在实时监控模板里（跟着段落走）。内容板底边现在有渐隐遮罩，
  // 会把落在那条带子上的提示条一起淡掉，所以挪到 body 下。
  // 注意：外壳的 toast 样式都写在 [data-monitor] 作用域里，直接搬到 body 会掉样式，
  // 所以外面套一个 data-monitor 的无形容器，既保住样式，又跳出遮罩范围。
  var toastBox = document.getElementById('toasts');
  if (toastBox && !toastBox.closest('body > [data-monitor]')) {
    var toastWrap = document.createElement('div');
    toastWrap.setAttribute('data-monitor', '');
    toastWrap.style.cssText = 'position:static;min-height:0;background:none;box-shadow:none;';
    document.body.appendChild(toastWrap);
    toastWrap.appendChild(toastBox);
  }

  // 放在最后：这两件事要用到上面定义的 COPY / 已渲染的监控段
  initLiveFolds();
  polishCopy();
})();
