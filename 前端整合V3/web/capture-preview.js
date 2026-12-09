/* 让「实时画面」真的接上流。
 *
 * 两条来源，按优先级：
 *   ① 采集在跑 → 轮询 http://127.0.0.1:8770/capture/frame.jpg
 *      这一路由采集控制口（capture_host.py 的 FrameTap）用 Windows Graphics Capture
 *      直接抓"被采集的那个窗口"本身，和采集端 `client/app.py --hwnd N` 看到的是同一块画面，
 *      所以画面里就是腾讯会议窗口 + 人像，没有桌面、没有自己的镜像。
 *   ② 采集没跑 → 退回浏览器 getDisplayMedia（Electron 主进程注册了取流回调，
 *      会挑一个窗口源；窗口源抓不动时自动退整屏）。
 *
 * 为什么不能全靠 ②：Chromium 的窗口源对腾讯会议这类 DirectComposition 窗口
 * 直接 NotReadableError，只能拿整屏，演示时画面里会出现整个桌面。
 *
 * 挂在 index.html / monitor.html 末尾，一行 <script src="capture-preview.js" defer>。
 */
(function () {
  'use strict';
  var video = document.getElementById('streamVideo');
  var empty = document.getElementById('streamEmpty');
  var frame = document.getElementById('streamFrame');
  if (!video) return;
  console.log('[capPreview] loaded');

  var CAP_HOST = 'http://127.0.0.1:8770';
  var stream = null;
  var starting = false;
  var screenFallback = false;
  var useTap = false;

  // ---------------------------------------------------------------- ① 采集口抓帧
  var tapImg = document.createElement('img');
  tapImg.id = 'capTap';
  tapImg.alt = '采集画面';
  tapImg.style.cssText =
    'position:absolute;inset:0;width:100%;height:100%;object-fit:contain;' +
    'background:#0b0f14;display:none;';
  (frame || video.parentNode || document.body).appendChild(tapImg);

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

  function tapTick() {
    fetch(CAP_HOST + '/capture/state', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        var run = !!(s && s.ok && s.running);
        if (run) {
          useTap = true;
          tapImg.style.display = '';
          if (empty) empty.style.display = 'none';
          if (frame) frame.setAttribute('data-state', 'live');
          // 加时间戳绕开缓存；采集口那边最多 4fps，页面 1.5s 换一张足够
          tapImg.src = CAP_HOST + '/capture/frame.jpg?ts=' + Date.now();
          stopStream();                       // 采集口已经有画面，别让浏览器那路白占 CPU
        } else if (useTap) {
          useTap = false;
          tapImg.style.display = 'none';
          tapImg.removeAttribute('src');
          setEmpty(true, '采集未启动');
          startStream();
        }
      })
      .catch(function () { /* 采集口没开：不管，走 ② */ });
  }
  setInterval(tapTick, 1500);
  setTimeout(tapTick, 200);

  // ---------------------------------------------------------------- ② 浏览器取流
  function stopStream() {
    if (stream) {
      stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      stream = null;
    }
    try { video.srcObject = null; } catch (e) {}
  }

  function startStream() {
    if (starting || stream || useTap) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) return;
    starting = true;
    navigator.mediaDevices
      .getDisplayMedia({ video: { frameRate: 15 }, audio: false })
      .then(function (s) {
        if (useTap) { s.getTracks().forEach(function (t) { t.stop(); }); return; }
        stream = s;
        video.srcObject = s;
        video.play().catch(function () {});
        setEmpty(false);
        s.getVideoTracks()[0].addEventListener('ended', function () {
          stream = null;
          if (!useTap) setTimeout(startStream, 1200);
        });
      })
      .catch(function (err) {
        console.log('[capPreview] fail', err && err.name, err && err.message);
        // 窗口源抓不动 → 让主进程改抓整屏再试一次
        if (err && err.name === 'NotReadableError' && !screenFallback &&
            window.shellAPI && window.shellAPI.capSetMode) {
          screenFallback = true;
          try { window.shellAPI.capSetMode('screen'); } catch (e) {}
          starting = false;
          setTimeout(startStream, 600);
          return;
        }
        if (!useTap) setEmpty(true, '画面没接上（点「开始采集」后这里显示采集画面）');
      })
      .finally(function () { starting = false; });
  }

  // 页面一打开就试一次；拿不到就等采集口那边起
  setTimeout(startStream, 400);

  // 页面会随数据刷新重渲染 #streamCard，注入的 <img> 会被一起清掉。
  // 观察 DOM，发现它不在文档里就重新挂回去 —— 否则"采集在跑但画面又变回空态"。
  var mo = new MutationObserver(function () {
    if (useTap && tapImg.parentNode !== (frame || video.parentNode)) {
      (frame || video.parentNode || document.body).appendChild(tapImg);
      tapImg.style.display = '';
      tapImg.src = CAP_HOST + '/capture/frame.jpg?ts=' + Date.now();
      if (empty) empty.style.display = 'none';
    }
  });
  mo.observe(document.body, { childList: true, subtree: true });

  window.__capPreview = { refresh: tapTick, get usingTap() { return useTap; } };
})();
