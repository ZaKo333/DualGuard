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

  // 双缓冲：新帧先在离屏 Image 里解码完，再一次性换 src。
  // 直接改 <img src> 会先白一下再出新图，看着就是"卡"。
  var frontUrl = null;
  var pending = false;
  var decodeImg = new Image();

  function pushFrame() {
    if (pending) return;                    // 上一帧还没解码完，不排队
    pending = true;
    var url = CAP_HOST + '/capture/frame.jpg?ts=' + Date.now();
    decodeImg.onload = function () {
      var next = url;
      var old = frontUrl;
      frontUrl = next;
      tapImg.src = next;
      // 给浏览器一点时间接管，再回收上一张
      setTimeout(function () { if (old && old !== frontUrl) URL.revokeObjectURL && 0; }, 200);
      pending = false;
    };
    decodeImg.onerror = function () { pending = false; };
    decodeImg.src = url;
  }

  function tapTick() {
    fetch(CAP_HOST + '/capture/state', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        var run = !!(s && s.ok && s.running);
        if (run) {
          var first = !useTap;
          useTap = true;
          tapImg.style.display = '';
          if (empty) empty.style.display = 'none';
          if (frame) frame.setAttribute('data-state', 'live');
          if (first) stopStream();          // 采集口已经有画面，别让浏览器那路白占 CPU
        } else if (useTap) {
          useTap = false;
          tapImg.style.display = 'none';
          tapImg.removeAttribute('src');
          frontUrl = null;
          // 采集口自己停了要把原因说出来：目标窗口被关掉时 :8770 会带 error 回来
          //（「目标窗口已关闭（或被系统回收），采集已自动停止；请重新选窗口再开始」）。
          // 原来这里一律写「采集未启动」，等于把原因丢掉，看的人只能猜。
          setEmpty(true, (s && s.error) ? s.error : '采集未启动');
          // 状态条那条线是 capture-host.js 的 2 秒轮询，读的是同一个 /capture/state。
          // 这里已经确认停了，就顺手催它一拍，别让左边还挂着「采集中 · …」。
          if (window.__capPoll) { try { window.__capPoll(); } catch (e) {} }
          startStream();
        }
        schedule();
      })
      .catch(function () { schedule(); });
  }

  // 采集在跑就跟到 ~8fps，没跑就 1.5 秒看一眼（纯状态轮询，不拉图）
  var timer = null;
  function schedule() {
    if (timer) window.clearTimeout(timer);
    timer = window.setTimeout(tapTick, useTap ? 120 : 1500);
    if (useTap) pushFrame();
  }
  setTimeout(tapTick, 200);

  // ---------------------------------------------------------------- ② 浏览器取流
  function stopStream() {
    if (stream) {
      stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      stream = null;
    }
    try { video.srcObject = null; } catch (e) {}
  }

  // 目标窗口被关掉时，getDisplayMedia 会一直抛/轨道立刻 ended。原来每次都 setTimeout 重启，
  // 于是日志无限涨（第四轮实测 5.8MB/h）。这里限次数，超了就停手并把话说明白。
  var streamFails = 0;
  function giveUpPreview() {
    setEmpty(true, '预览目标窗口已关闭（或切走了），点「开始采集」重新选窗口');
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
        streamFails = 0;
        setEmpty(false);
        s.getVideoTracks()[0].addEventListener('ended', function () {
          stream = null;
          streamFails += 1;
          if (useTap) return;
          if (streamFails <= 2) { setTimeout(startStream, 1200); return; }
          giveUpPreview();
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
        streamFails += 1;
        if (!useTap) {
          if (streamFails > 3) { giveUpPreview(); return; }
          setEmpty(true, '画面没接上（点「开始采集」后这里显示采集画面）');
        }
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
      pushFrame();
      if (empty) empty.style.display = 'none';
    }
  });
  mo.observe(document.body, { childList: true, subtree: true });


  // ---- 让页面上的"检测状态"与真实链路一致 -------------------------------
  // 「开始检测」走页面的 DET 通道，CAPTURE 走 capture_host + 采集端，是两条
  // 独立的送帧路。只跑 CAPTURE 时 DET 从未启动，底部会一直挂着「检测未启动」，
  // 而右边判定卡明明已经在出结论 —— 现场一定被问住。
  function capRunning() {
    if (typeof window.__capRunning === 'boolean') return window.__capRunning;
    return false;
  }
  setInterval(function () {
    var el = document.getElementById('detectState');
    if (!el) return;
    if (capRunning()) {
      var txt = '采集中 · 服务端实时判定中（画面走 CAPTURE 这条链，本机回环上行）';
      if (el.textContent !== txt) {
        el.textContent = txt;
        el.dataset.tone = 'ok';
      }
    } else if (/画面走 CAPTURE/.test(el.textContent || '')) {
      el.textContent = '检测未启动 · 点「开始检测」把当前画面送服务端实时判定';
      el.dataset.tone = '';
    }
  }, 1200);

  document.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('#btnDetect') : null;
    if (!btn || !capRunning()) return;
    e.preventDefault();
    e.stopPropagation();
    var el = document.getElementById('detectState');
    if (el) {
      el.textContent = '已经在采集中 —— 这条链自己把帧送到服务端，不用再点「开始检测」';
      el.dataset.tone = 'warn';
    }
  }, true);

  window.__capPreview = { refresh: tapTick, get usingTap() { return useTap; } };
})();
