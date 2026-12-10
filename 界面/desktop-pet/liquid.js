document.documentElement.setAttribute('data-liq','start');
/* 液态动效：canvas 光团漂移 + 球体轻微形变（纯 JS，不抓屏，开销可忽略） */
(function () {
  var host = document.querySelector('.pet-window');
  if (!host) return;
  var ball = host.querySelector('.glass-ball');
  if (!ball) return;

  var SIZE = 112;
  var cv = document.createElement('canvas');
  cv.className = 'liquid';
  cv.width = SIZE; cv.height = SIZE;
  ball.appendChild(cv);
  var ctx = cv.getContext('2d');

  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* 光团：缓慢漂移的高光池，叠加混合 */
  var blobs = [
    { x: 0.32, y: 0.24, r: 0.34, sp: 0.37, ph: 0.0,  a: 0.50, w: 0.90 },
    { x: 0.68, y: 0.70, r: 0.30, sp: 0.28, ph: 2.1,  a: 0.34, w: 0.85 },
    { x: 0.52, y: 0.50, r: 0.46, sp: 0.19, ph: 4.0,  a: 0.22, w: 1.00 },
    { x: 0.20, y: 0.76, r: 0.24, sp: 0.44, ph: 1.2,  a: 0.20, w: 0.80 }
  ];

  function stateColor() {
    var v = getComputedStyle(host).getPropertyValue('--state-color').trim();
    return v || '#0A84FF';
  }
  function hexToRgb(hex) {
    hex = hex.replace('#', '');
    if (hex.length === 3) hex = hex[0]+hex[0]+hex[1]+hex[1]+hex[2]+hex[2];
    var n = parseInt(hex, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  var t0 = performance.now();
  var rgb = hexToRgb(stateColor());
  var lastColorCheck = 0;

  function draw(now) {
    var t = (now - t0) / 1000;
    if (now - lastColorCheck > 500) { rgb = hexToRgb(stateColor()); lastColorCheck = now; }

    ctx.clearRect(0, 0, SIZE, SIZE);
    ctx.globalCompositeOperation = 'lighter';

    for (var i = 0; i < blobs.length; i++) {
      var b = blobs[i];
      var dx = Math.sin(t * b.sp + b.ph) * 0.10 + Math.sin(t * b.sp * 0.37 + b.ph * 2) * 0.05;
      var dy = Math.cos(t * b.sp * 0.83 + b.ph) * 0.10 + Math.cos(t * b.sp * 0.29 + b.ph) * 0.04;
      var cx = (b.x + dx) * SIZE;
      var cy = (b.y + dy) * SIZE;
      var rr = b.r * SIZE * (1 + Math.sin(t * b.sp * 0.6 + b.ph) * 0.08);
      var g = ctx.createRadialGradient(cx, cy, 0, cx, cy, rr);
      var a = b.a * (0.82 + Math.sin(t * 0.9 + b.ph) * 0.18);
      g.addColorStop(0, 'rgba(255,255,255,' + (a * b.w).toFixed(3) + ')');
      g.addColorStop(0.35, 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',' + (a * 0.42).toFixed(3) + ')');
      g.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(cx, cy, rr, 0, Math.PI * 2); ctx.fill();
    }
  }

  if (!reduce) {
    var last = 0;
    (function loop(now) {
      if (now - last > 33) { last = now; draw(now); }
      requestAnimationFrame(loop);
    })(performance.now());

    /* 球体本身的液体形变：很轻的呼吸 + 侧向挤压 */
    (function wobble() {
      var t = (performance.now() - t0) / 1000;
      var sx = 1 + Math.sin(t * 0.9) * 0.012;
      var sy = 1 - Math.sin(t * 0.9) * 0.012;
      var ty = Math.sin(t * 0.6) * 1.2;
      ball.style.transform = 'translateY(' + ty.toFixed(2) + 'px) scale(' + sx.toFixed(4) + ',' + sy.toFixed(4) + ')';
      requestAnimationFrame(wobble);
    })();
  } else {
    draw(performance.now());
  }
})();