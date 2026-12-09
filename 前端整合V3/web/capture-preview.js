/* 让「实时画面」真的接上流。
 *
 * 背景：index.html / monitor.html 里那一大块 <video id="streamVideo"> 一直是空的，
 * 旁边的说明文字写着 getDisplayMedia，但页面里没有任何一行代码真的调它，
 * 所以永远显示"画面未接入"。这个脚本补上那一行。
 *
 * 取流走 Electron 主进程注册的 setDisplayMediaRequestHandler（见 ui-shell/main.js），
 * 它会挑一个窗口源（优先标题含"腾讯会议"的）交给这里。
 * 在普通浏览器里打开会弹系统的选择框，一样能用。
 *
 * 挂在 index.html / monitor.html 末尾，一行 <script src="capture-preview.js" defer>。
 */
(function () {
  'use strict';
  var video = document.getElementById('streamVideo');
  var empty = document.getElementById('streamEmpty');
  var frame = document.getElementById('streamFrame');
  console.log('[capPreview] loaded, video=', !!video);
  if (!video) return;

  var stream = null;
  var starting = false;
  var wanted = true;          // 默认自动接上；用户点"停止"后置 false
  var failures = 0;
  var screenFallback = false;

  // 把"画面到底接上没有"回报给本机采集口（8770），这样不靠肉眼也能查：
  //   curl http://127.0.0.1:8770/capture/state  →  preview: {ok:true,w,h,label}
  // 页面自己看不到主进程的日志，这条路是唯一能验证的通道。
  var REPORT_URL = 'http://127.0.0.1:8770/capture/preview';
  function report(ok, s) {
    var w = 0, h = 0, label = '';
    try {
      var track = s && s.getVideoTracks()[0];
      var st = track && track.getSettings ? track.getSettings() : null;
      w = (st && st.width) || 0;
      h = (st && st.height) || 0;
      label = (track && track.label) || '';
    } catch (e) {}
    try {
      fetch(REPORT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ok: !!ok, w: w, h: h, label: label, at: Date.now() / 1000 })
      }).catch(function () {});
    } catch (e) {}
  }

  function setEmpty(show, text) {
    if (empty) {
      empty.style.display = show ? '' : 'none';
      if (show && text) {
        var strong = empty.querySelector('strong');
        if (strong) strong.textContent = text;
      }
    }
    if (frame) frame.setAttribute('data-state', show ? 'idle' : 'live');
  }

  function stop() {
    wanted = false;
    if (stream) {
      stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      stream = null;
    }
    try { video.srcObject = null; } catch (e) {}
    setEmpty(true, '画面未接入');
  }

  function start() {
    if (starting || stream) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
      setEmpty(true, '这个环境拿不到画面');
      return;
    }
    starting = true;
    wanted = true;
    console.log('[capPreview] requesting getDisplayMedia');
    navigator.mediaDevices
      .getDisplayMedia({
        video: { frameRate: 15 },
        audio: false
      })
      .then(function (s) {
        stream = s;
        failures = 0;
        video.srcObject = s;
        video.play().catch(function () {});
        setEmpty(false);
        try { var tr = s.getVideoTracks()[0]; console.log('[capPreview] stream ok', tr && tr.label, JSON.stringify(tr && tr.getSettings ? tr.getSettings() : {})); } catch (e) {}
        report(true, s);
        s.getVideoTracks()[0].addEventListener('ended', function () {
          stream = null;
          report(false, null);
          if (wanted) setTimeout(start, 1200);   // 采集窗口关掉后自动重连
        });
      })
      .catch(function (err) {
        console.log('[capPreview] fail', err && err.name, err && err.message);
        // 窗口源常见失败：目标窗口最小化 / 被 DWM 合成丢弃（NotReadableError）。
        // 退一步抓整屏 —— 演示时"看得到画面"比"抓得准"更重要。
        if (err && err.name === 'NotReadableError' && !screenFallback &&
            window.shellAPI && window.shellAPI.capSetMode) {
          screenFallback = true;
          try { window.shellAPI.capSetMode('screen'); } catch (e) {}
          console.log('[capPreview] 退整屏再试一次');
          starting = false;
          setTimeout(start, 600);
          return;
        }
        failures += 1;
        setEmpty(true, failures > 3 ? '画面没接上（可点右侧「开始采集」重试）' : '正在接画面…');
        // 失败一般是"窗口还没出来/被最小化"，退避重试几次就够，不刷屏
        if (wanted && failures <= 6) setTimeout(start, 2000 * failures);
      })
      .finally(function () { starting = false; });
  }

  // 让页面上那两个原本没接线的按钮真的起作用
  var btnOpen = document.getElementById('btnOpenScreen');
  if (btnOpen) {
    btnOpen.addEventListener('click', function () { start(); }, true);
  }
  var btnCamera = document.getElementById('btnCamera');
  if (btnCamera) {
    btnCamera.addEventListener('click', function () { start(); }, true);
  }
  var btnStop = document.getElementById('btnStopCapture');
  if (btnStop) {
    btnStop.addEventListener('click', function () { stop(); }, true);
  }

  // 页面一进来就接（壳里没有"授权对话框"，不会打扰用户）
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { setTimeout(start, 300); });
  } else {
    setTimeout(start, 300);
  }

  window.__capPreview = { start: start, stop: stop, get stream() { return stream; } };
})();
