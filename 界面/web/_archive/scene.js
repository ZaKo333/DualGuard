/* 环境场景：慢速流动的柔光色团，给玻璃一层「可折射」的底 */
(function () {
  var DESKTOP = new URLSearchParams(location.search).get('bg') === 'desktop';
  if (DESKTOP) {
    document.documentElement.style.background = 'transparent';
    document.addEventListener('DOMContentLoaded', function () {
      document.body.classList.add('desktop-glass');
      if (document.querySelector('.winbar')) return;
      var bar = document.createElement('div');
      bar.className = 'winbar';
      bar.innerHTML = '<button data-w="min" aria-label="最小化">&#8211;</button>' +
                      '<button data-w="max" aria-label="最大化">&#9633;</button>' +
                      '<button data-w="close" aria-label="关闭">&#10005;</button>';
      bar.addEventListener('click', function (e) {
        var b = e.target.closest('button[data-w]'); if (!b) return;
        var api = window.shellAPI; if (!api) return;
        if (b.dataset.w === 'min') api.minimize();
        else if (b.dataset.w === 'max') api.toggleMax();
        else api.close();
      });
      document.body.appendChild(bar);
      if (!document.getElementById('lg-warp-defs')) {
        var svgNS = 'http://www.w3.org/2000/svg';
        var svg = document.createElementNS(svgNS, 'svg');
        svg.setAttribute('id', 'lg-warp-defs');
        svg.setAttribute('width', '0'); svg.setAttribute('height', '0');
        svg.style.cssText = 'position:absolute;width:0;height:0;overflow:hidden';
        svg.innerHTML =
          '<filter id="lg-warp" x="-15%" y="-15%" width="130%" height="130%">' +
            '<feTurbulence type="fractalNoise" baseFrequency="0.006 0.010" numOctaves="2" seed="11" result="noise">' +
              '<animate attributeName="baseFrequency" dur="24s" repeatCount="indefinite" ' +
                'values="0.006 0.010;0.011 0.007;0.008 0.012;0.006 0.010"/>' +
            '</feTurbulence>' +
            '<feDisplacementMap in="SourceGraphic" in2="noise" scale="18" ' +
              'xChannelSelector="R" yChannelSelector="G"/>' +
          '</filter>';
        document.body.appendChild(svg);
      }
    });
    return;
  }
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const canvas = document.createElement('canvas');
  canvas.id = 'ambient-scene';
  canvas.setAttribute('aria-hidden', 'true');
  Object.assign(canvas.style, {
    position: 'fixed', inset: '0', width: '100%', height: '100%',
    zIndex: '0', pointerEvents: 'none', display: 'block'
  });
  document.documentElement.insertBefore(canvas, document.body);

  const ctx = canvas.getContext('2d', { alpha: false });
  const BLOBS = [
    { x: 0.10, y: 0.12, r: 0.55, c: [255, 158, 92], a: 0.98, sx: 0.030, sy: 0.020, p: 0.0 },
    { x: 0.86, y: 0.10, r: 0.50, c: [108, 156, 255], a: 0.96, sx: 0.024, sy: 0.028, p: 1.7 },
    { x: 0.88, y: 0.88, r: 0.52, c: [82, 210, 180], a: 0.94, sx: 0.021, sy: 0.024, p: 3.1 },
    { x: 0.12, y: 0.90, r: 0.50, c: [178, 132, 255], a: 0.92, sx: 0.026, sy: 0.018, p: 4.4 },
    { x: 0.50, y: 0.52, r: 0.42, c: [255, 232, 186], a: 0.75, sx: 0.017, sy: 0.022, p: 2.3 }
  ];

  let w = 0, h = 0, dpr = 1, raf = 0, t0 = performance.now(), visible = true;

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    w = canvas.clientWidth; h = canvas.clientHeight;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw(0);
  }

  function draw(elapsed) {
    const t = reduce ? 0 : elapsed / 1000;
    const base = ctx.createLinearGradient(0, 0, w, h);
    base.addColorStop(0, '#E7D3B8');
    base.addColorStop(0.48, '#C6D6F2');
    base.addColorStop(1, '#E4D0BA');
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, w, h);

    ctx.globalCompositeOperation = 'source-over';
    for (const b of BLOBS) {
      const cx = (b.x + Math.sin(t * b.sx + b.p) * 0.035) * w;
      const cy = (b.y + Math.cos(t * b.sy + b.p) * 0.030) * h;
      const r = Math.max(w, h) * b.r;
      const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r);
      const [cr, cg, cb] = b.c;
      g.addColorStop(0, `rgba(${cr},${cg},${cb},${b.a * 0.55})`);
      g.addColorStop(0.45, `rgba(${cr},${cg},${cb},${b.a * 0.20})`);
      g.addColorStop(1, `rgba(${cr},${cg},${cb},0)`);
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  function loop(now) {
    if (visible) draw(now - t0);
    raf = requestAnimationFrame(loop);
  }

  const start = () => { if (!raf) raf = requestAnimationFrame(loop); };
  const stop = () => { if (raf) { cancelAnimationFrame(raf); raf = 0; } };

  document.addEventListener('visibilitychange', () => {
    visible = !document.hidden;
    if (visible) start(); else stop();
  });
  addEventListener('resize', resize, { passive: true });
  resize();
  if (!reduce) start();
  window.__ambientScene = { draw, stop, start };
})();