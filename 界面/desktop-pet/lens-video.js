/* lens-video.js：桌面流 → 画进 224² canvas（正确裁切）→ SVG 位移滤镜扭曲 */
(function () {
  if (!/[?&]lens=filter/.test(location.search)) return;
  var pet = document.getElementById('pet');
  var cv = document.getElementById('lensCanvas');
  var video = document.getElementById('lensVideo');
  if (!pet || !cv || !video || !window.captureAPI) return;

  pet.setAttribute('data-lens', 'filter');
  var ctx = cv.getContext('2d');
  var info = null, bounds = null, drawTimer = null;

  function draw() {
    if (!info || !bounds || video.readyState < 2) return;
    var vw = video.videoWidth, vh = video.videoHeight;
    if (!vw) return;
    var kx = vw / info.width, ky = vh / info.height;
    var sx = (bounds.x + 24 - info.x) * kx;
    var sy = (bounds.y + 24 - info.y) * ky;
    var sw = 112 * kx, sh = 112 * ky;
    ctx.clearRect(0, 0, cv.width, cv.height);
    try { ctx.drawImage(video, sx, sy, sw, sh, 0, 0, cv.width, cv.height); } catch (e) {}
  }

  captureAPI.source().then(function (s) {
    info = s.screen;
    return navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { mandatory: { chromeMediaSource: 'desktop', chromeMediaSourceId: s.id,
                            maxWidth: 1920, maxHeight: 1080, maxFrameRate: 15 } }
    });
  }).then(function (stream) {
    video.srcObject = stream;
    video.play().catch(function () {});
    drawTimer = setInterval(draw, 90);
  }).catch(function (e) { console.error('[lens]', e); });

  if (window.petAPI && window.petAPI.onBounds) window.petAPI.onBounds(function (b) { bounds = b; });
  captureAPI.bounds().then(function (b) { bounds = b; }).catch(function () {});
})();