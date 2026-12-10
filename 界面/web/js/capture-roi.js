/**
 * 手动框选人脸：在采集预览上拖一个框，锁定后采集端只送这块。
 *
 * 为什么要有：会议里人脸常有 200px 不到（宫格布局更小），自动定位在这种
 * 画面上会选偏（实测选到 609x902 一整块黑边），复核就回「未检测到人脸」。
 * 框一次锁住，演讲者/宫格切换都不跑偏。
 *
 * 坐标：预览是 object-fit:contain，所以要先把鼠标位置折算回图片内容区，
 * 再除以图片原始尺寸得到 0~1 的归一化框 —— 归一化是唯一不随窗口缩放漂移的表示。
 */
(function () {
  'use strict';

  var mounted = false;

  function base() {
    try {
      var q = new URLSearchParams(location.search).get('capture');
      if (q) return q.replace(/\/+$/, '');
    } catch (e) { /* 老内核 */ }
    return 'http://127.0.0.1:8770';
  }

  function tapImg() { return document.getElementById('capTap'); }
  function sel() { return document.getElementById('capSel'); }

  function toast(msg, bad) {
    var t = document.getElementById('capRoiToast');
    if (!t) return;
    t.textContent = msg;
    t.style.color = bad ? '#d14343' : '#0f5f58';
    t.style.opacity = '1';
    clearTimeout(t._h);
    t._h = setTimeout(function () { t.style.opacity = '0'; }, 3600);
  }

  /** 图片 contain 后的内容矩形（相对视口）。 */
  function contentRect(img) {
    var r = img.getBoundingClientRect();
    var nw = img.naturalWidth || 0, nh = img.naturalHeight || 0;
    if (!nw || !nh) return null;
    var s = Math.min(r.width / nw, r.height / nh);
    var w = nw * s, h = nh * s;
    return { x: r.left + (r.width - w) / 2, y: r.top + (r.height - h) / 2, w: w, h: h, nw: nw, nh: nh };
  }

  function startPick() {
    var img = tapImg();
    if (!img || img.style.display === 'none' || !img.naturalWidth) {
      toast('先点「开始采集」，有画面了再框', true);
      return;
    }
    var content = contentRect(img);
    if (!content) { toast('画面还没解出来，等一下再框', true); return; }

    var layer = document.createElement('div');
    layer.id = 'capRoiLayer';
    layer.style.cssText = 'position:fixed;z-index:99999;cursor:crosshair;background:rgba(15,95,88,.08);' +
      'border:1px dashed rgba(15,95,88,.65);left:' + content.x + 'px;top:' + content.y + 'px;' +
      'width:' + content.w + 'px;height:' + content.h + 'px';

    var band = document.createElement('div');
    band.style.cssText = 'position:absolute;border:2px solid #0f5f58;background:rgba(15,95,88,.18);' +
      'display:none;pointer-events:none';
    layer.appendChild(band);
    document.body.appendChild(layer);

    var sx = 0, sy = 0, dragging = false;

    function pos(e) {
      return { x: e.clientX - content.x, y: e.clientY - content.y };
    }

    layer.addEventListener('mousedown', function (e) {
      dragging = true;
      var p = pos(e);
      sx = p.x; sy = p.y;
      band.style.display = '';
      band.style.left = sx + 'px';
      band.style.top = sy + 'px';
      band.style.width = '0px';
      band.style.height = '0px';
      e.preventDefault();
    });

    layer.addEventListener('mousemove', function (e) {
      if (!dragging) return;
      var p = pos(e);
      var x = Math.min(sx, p.x), y = Math.min(sy, p.y);
      band.style.left = x + 'px';
      band.style.top = y + 'px';
      band.style.width = Math.abs(p.x - sx) + 'px';
      band.style.height = Math.abs(p.y - sy) + 'px';
    });

    layer.addEventListener('mouseup', function (e) {
      if (!dragging) return;
      dragging = false;
      var p = pos(e);
      var x = Math.min(sx, p.x), y = Math.min(sy, p.y);
      var w = Math.abs(p.x - sx), h = Math.abs(p.y - sy);
      cleanup();
      if (w < 24 || h < 24) { toast('框太小了，重来一次', true); return; }
      var rect = [
        Math.max(0, Math.min(1, x / content.w)),
        Math.max(0, Math.min(1, y / content.h)),
        Math.max(0.05, Math.min(1, w / content.w)),
        Math.max(0.05, Math.min(1, h / content.h))
      ].map(function (v) { return Math.round(v * 10000) / 10000; });
      apply(rect);
    });

    document.addEventListener('keydown', onEsc);
    function onEsc(e) { if (e.key === 'Escape') { cleanup(); toast('已取消'); } }
    function cleanup() {
      document.removeEventListener('keydown', onEsc);
      if (layer.parentNode) layer.parentNode.removeChild(layer);
    }
    toast('拖一个框把人脸圈住（Esc 取消）');
  }

  function apply(rect) {
    var el = sel();
    var hwnd = el ? parseInt(el.value, 10) : 0;
    if (!hwnd) { toast('先选一个窗口', true); return; }
    var title = el && el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '';
    toast('正在按框重新起采集…');
    // 已经在采就必须先停：采集端不认"边跑边换框"
    fetch(base() + '/capture/stop', { method: 'POST', body: '{}' })
      .catch(function () {})
      .then(function () {
        return fetch(base() + '/capture/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ hwnd: hwnd, title: title, rect: rect })
        });
      })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          toast('已锁定手动框选 ' + rect.map(function (v) { return (v * 100).toFixed(0) + '%'; }).join(' , '));
          if (window.__capPoll) window.__capPoll();
        } else {
          toast('起采集失败：' + ((d && (d.error || d.hint)) || '未知'), true);
        }
      })
      .catch(function (e) { toast('连不上 8770：' + e.message, true); });
  }

  function mount() {
    if (mounted) return;
    var bar = document.getElementById('capBar');
    var face = document.getElementById('btnFaceBox');
    if (!bar || !face) return;
    mounted = true;

    // 2026-12-09：不再另起一个「框选人脸」按钮。页面上原来有两个同名按钮，
    // 演示时没人知道该点哪个。这里直接接管产品自带的 #btnFaceBox。
    //   ⚠ 实时监控页是从 <template> 克隆进来的，每次切页 #btnFaceBox 都是新元素，
    //     所以监听必须挂在 document 上（capture 阶段），不能绑在某个具体节点上。
    function faceBtn() { return document.getElementById('btnFaceBox'); }
    function enable() {
      var b = faceBtn();
      if (!b) return;
      if (b.disabled) b.disabled = false;
      if (b.style.opacity !== '1') b.style.opacity = '1';
      if (b.style.pointerEvents !== 'auto') b.style.pointerEvents = 'auto';
      if (b.title !== '框选采集区域：圈出画面里要送鉴真的那一块（不框就自动找人脸）') {
        b.title = '框选采集区域：圈出画面里要送鉴真的那一块（不框就自动找人脸）';
      }
    }
    enable();
    document.addEventListener('click', function (e) {
      var t = e.target;
      while (t && t !== document) {
        if (t.id === 'btnFaceBox') {
          e.preventDefault();
          e.stopPropagation();
          startPick();
          return;
        }
        t = t.parentNode;
      }
    }, true);
    // 产品脚本会在切来源/开关画面时把它重新置灰，或被整页替换，这里盯着抢回来
    new MutationObserver(enable).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });

    var t = document.createElement('span');
    t.id = 'capRoiToast';
    t.style.cssText = 'font-size:11.5px;color:#0f5f58;opacity:0;transition:opacity .25s';
    bar.appendChild(t);
  }

  // 采集条由 capture-host.js 动态插进 #streamCard，等它出现
  new MutationObserver(function () { mount(); })
    .observe(document.body, { childList: true, subtree: true });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount);
  } else {
    mount();
  }
})();
