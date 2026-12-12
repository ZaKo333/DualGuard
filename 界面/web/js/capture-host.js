/* 采集控制条 —— 网页当采集端的遥控器
 *
 * 采集必须跑成本机进程（WGC 抓屏 + WASAPI 回环，浏览器没有这些权限），但演示只允许一个交互窗口，
 * 所以采集进程不带界面，由这里列窗口 / 开始 / 停止。
 * 对应服务端：程序\tools\capture_host.py（默认 127.0.0.1:8770）。
 *
 * 只做控制；实时画面仍走 /ws/view 的会话结论（服务端下行不含图像）。
 */
(function () {
  'use strict';

  var BASE = (function () {
    try {
      var q = new URLSearchParams(location.search).get('capture');
      if (q) return q.replace(/\/+$/, '');
    } catch (e) { /* 老内核没有 URLSearchParams */ }
    return 'http://127.0.0.1:8770';
  })();

  var mounted = false;
  var sel = null, dot = null, txt = null, timer = null;
// 服务端最近一次 /capture/start 实际抓的是谁（picked:{hwnd,title,kind}）
var lastPicked = null;

  function el(id) { return document.getElementById(id); }

  function build(card) {
    var bar = document.createElement('div');
    bar.id = 'capBar';
    bar.style.cssText = [
      'display:flex', 'align-items:center', 'gap:8px', 'flex-wrap:wrap',
      'padding:10px 14px', 'border-bottom:1px solid rgba(0,0,0,.06)',
      'font-size:12px', 'color:#5b6472'
    ].join(';');
    bar.innerHTML = [
      '<span style="letter-spacing:.08em;font-size:10.5px;color:#8a94a6">CAPTURE</span>',
      '<select id="capSel" style="max-width:320px;padding:4px 6px;border:1px solid rgba(0,0,0,.12);',
      'border-radius:8px;background:#fff;font-size:12px;color:#2b3341"></select>',
      '<button id="capRefresh" type="button" style="padding:4px 10px;border:1px solid rgba(0,0,0,.12);',
      'border-radius:8px;background:#fff;cursor:pointer;font-size:12px">刷新窗口</button>',
      '<button id="capStart" type="button" style="padding:4px 12px;border:0;border-radius:8px;',
      'background:#0f5f58;color:#fff;cursor:pointer;font-size:12px">开始采集</button>',
      '<button id="capStop" type="button" style="padding:4px 10px;border:1px solid rgba(0,0,0,.12);',
      'border-radius:8px;background:#fff;cursor:pointer;font-size:12px">停止</button>',
      '<span style="margin-left:auto;display:flex;align-items:center;gap:6px">',
      '<i id="capDot" style="width:7px;height:7px;border-radius:50%;background:#c3c9d4;display:inline-block"></i>',
      '<span id="capTxt">未连接采集控制口</span></span>'
    ].join('');

    var hd = card.querySelector('.card-hd');
    if (hd && hd.nextSibling) card.insertBefore(bar, hd.nextSibling);
    else card.insertBefore(bar, card.firstChild);

    sel = el('capSel'); dot = el('capDot'); txt = el('capTxt');

    el('capRefresh').addEventListener('click', function () { loadWindows().catch(function () {}); });

    el('capStart').addEventListener('click', function () {
      var hwnd = parseInt(sel && sel.value, 10);
      if (!hwnd) { setState(false, '先选一个窗口', '#d14343'); return; }
      txt.textContent = '正在启动采集…';
      call('/capture/start', { hwnd: hwnd }).then(function (d) {
        if (d.ok) {
          // 服务端现在会回 picked:{hwnd,title,kind}。页面选的和它抓的不一致时，
          // 说明有人抢先改了目标（自动联动/另一个页面），这时候必须说出来。
          lastPicked = d.picked || null;          poll();
        } else setState(false, '启动失败：' + (d.error || d.hint || '未知'), '#d14343');
      }).catch(function (e) { setState(false, '连不上 8770：' + e.message, '#d14343'); });
    });

    el('capStop').addEventListener('click', function () {
      txt.textContent = '正在停止…';
      call('/capture/stop', {}).then(poll).catch(function () { poll(); });
    });
  }

  // 当前选中项属于哪个分组（会议窗口 / 播放器窗口 / 其他窗口）
  function pickedGroup() {
    if (!sel) return '';
    var o = sel.options[sel.selectedIndex];
    var pg = o && o.parentNode;
    return (pg && pg.tagName === 'OPTGROUP') ? pg.label : '';
  }

  function setState(running, label, color, reason) {
    // 把真实状态挂到 window 上：页面自己的「检测未启动」文案、以及别的脚本
    // 都靠它判断这条链在不在跑，避免再用正则去猜状态条的文字。
    window.__capRunning = !!running;
    window.__capLabel = label || '';
    window.__capReason = reason || '';
    if (!dot || !txt) return;
    dot.style.background = color;
    txt.title = reason || '';   // 正文写短，原因挂在悬停上
    // 采集中：状态行本来就有「采集中 · <title>」，所以只在**和下拉选择不一致**时
    // 补一句 —— 多半是自动联动或另一个页面抢先改了目标，这种"看着抓 A、其实抓 B"
    // 最容易看错，必须用琥珀色点出来；一致就一个字都不多加。
    if (running && lastPicked && lastPicked.title) {
      var mine = parseInt(sel && sel.value, 10);
      if (Number(lastPicked.hwnd) !== mine) {
        txt.style.color = '#b7791f';
        txt.textContent = label + ' · 服务端抓的是「' + lastPicked.title + '」，和你选的不一样';
        return;
      }
    }
    // 没在采的时候补一句「默认抓谁」：没有会议窗口时默认会落到播放器上，
    // 不写出来，演示时会以为在抓会议。
    var g = pickedGroup();
    if (!running && g && label === '采集未启动') {
      label += ' · 默认抓' + g.replace(/窗口$/, '') + '（没有会议窗口）';
      if (g === GROUPS[1]) { txt.style.color = '#b7791f'; } else { txt.style.color = ''; }
      txt.textContent = label;
      return;
    }
    txt.style.color = '';
    txt.textContent = label;
  }

  function call(path, body) {
    var opt = body
      ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
      : { method: 'GET' };
    return fetch(BASE + path, opt).then(function (r) { return r.json(); });
  }

  // 覆盖层窗口（NVIDIA Overlay / Share 这类全屏透明层）截出来永远 0 帧：
  // 1号 的客户端 exe 已经把它们从候选里剔了，页面这边同样排到最后并标出来，
  // 免得一进来默认选中面积最大的那个覆盖层，点了「开始采集」以为在抓屏。
  function isOverlay(w) {
    var exe = String(w.exe || '').toLowerCase();
    var t = String(w.title || '').toLowerCase();
    return exe.indexOf('overlay') >= 0 || exe.indexOf('nvidia share') >= 0 || t.indexOf('overlay') >= 0;
  }

  // 2号 13:26 + 1号 12:50：窗口行现在带 kind = meeting | media | other
  // （不变量 meeting === (kind === 'meeting')）。分组只用它，**不按 exe 猜**。
  // 手动框选/手动开始永远优先于这里的默认选中，所以默认值只影响"懒得选"的情况。
  var GROUPS = ['会议窗口', '播放器窗口', '其他窗口'];
  function groupOf(w) {
    if (w.meeting) return 0;                      // meeting 字段才是准的，kind 只是辅助
    if (String(w.kind || '').toLowerCase() === 'media') return 1;
    return 2;
  }

  function loadWindows() {
    return call('/capture/windows').then(function (d) {
      var keep = sel.value;
      sel.innerHTML = '';
      // 组内排序：覆盖层最后，其余按面积从大到小
      var wins = (d.windows || []).slice().sort(function (a, b) {
        var ga = groupOf(a), gb = groupOf(b);
        if (ga !== gb) return ga - gb;
        var oa = isOverlay(a) ? 1 : 0, ob = isOverlay(b) ? 1 : 0;
        if (oa !== ob) return oa - ob;
        return ((b.width || 0) * (b.height || 0)) - ((a.width || 0) * (a.height || 0));
      });
      var curGroup = -1, host = sel;
      wins.forEach(function (w) {
        var g = groupOf(w);
        if (g !== curGroup) {
          curGroup = g;
          host = document.createElement('optgroup');
          host.label = GROUPS[g];
          sel.appendChild(host);
        }
        var o = document.createElement('option');
        o.value = w.hwnd;
        o.textContent = (w.meeting ? '★ ' : '') +
                        (g === 1 ? '▶ ' : '') +   // 分组已经写了「播放器窗口」，这里只用符号，免得重复
                        (w.title || '(无标题)') + '  ·  ' + w.exe +
                        '  ·  ' + w.width + 'x' + w.height +
                        (isOverlay(w) ? '  ⚠ 覆盖层，抓不到画面' : '');
        host.appendChild(o);
      });
      if (keep) sel.value = keep;
      if (!sel.options.length) {
        var o2 = document.createElement('option');
        o2.value = '';
        o2.textContent = '没有可抓的窗口（目标窗口别最小化）';
        sel.appendChild(o2);
      }
      // 没有会议窗口时默认会落到播放器窗口上——必须让人一眼看出来抓的是谁，
      // 否则演示时会以为在抓会议，实际抓的是播放器（0 人脸）。
      var picked = sel.options[sel.selectedIndex];
      var pg = picked && picked.parentNode && picked.parentNode.tagName === 'OPTGROUP'
        ? picked.parentNode.label : '';
      sel.title = picked ? picked.textContent : '';
      if (txt && !sel.disabled && pg) {
        txt.textContent = '采集未启动 · 默认抓' + pg.replace(/窗口$/, '') + '（没有会议窗口）';
        txt.style.color = pg === GROUPS[1] ? '#b7791f' : '';
      }
      return d;
    });
  }

  // 给别的脚本（手动框选）一个"立刻刷新一次状态"的口子
  window.__capPoll = function () { poll(); };

  function poll() {
    call('/capture/state').then(function (d) {
      if (d.running) setState(true, '采集中 · ' + (d.title || d.hwnd) + ' · ' + d.since_s + 's', '#30b34a');
      // 后端已经停了、而且给了原因（目标窗口被关掉 / 采集失败）——那就别写「采集未启动」，
      // 那读起来像"没人点过开始"。原因原文留在标题里，正文给短的，免得挤爆这一行。
      else if (d.error) setState(false, '采集已停止', '#b7791f', d.error);
      else setState(false, '采集未启动', '#c3c9d4');
    }).catch(function () {
      setState(false, '采集控制口没开（8770）', '#d14343');
    });
  }

  /* 实时监控页在 <template id="tplLiveMonitor"> 里，切过去才被克隆进 DOM，
     所以不能只在加载时找一次 —— 等 #streamCard 出现再挂。 */
  function mount() {
    if (mounted) return true;
    var card = document.getElementById('streamCard');
    if (!card) return false;
    build(card);
    mounted = true;
    loadWindows().catch(function () { setState(false, '采集控制口没开（8770）', '#d14343'); });
    poll();
    timer = setInterval(function () {
      if (!document.hidden) poll();          // 只在本页可见时轮询，别在后台空转
    }, 2000);
    // 窗口最小化时上面这条会停摆，状态行就停在最后一次读数上（看着像"还在采集"）。
    // 切回来先补一拍，别让人对着一行隔夜的「采集中」发愣。
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) poll();
    });
    return true;
  }

  function boot() {
    if (mount()) return;
    var mo = new MutationObserver(function () {
      if (mount()) mo.disconnect();
    });
    mo.observe(document.body, { childList: true, subtree: true });
    window.addEventListener('beforeunload', function () {
      mo.disconnect();
      if (timer) clearInterval(timer);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
