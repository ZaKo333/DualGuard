/* 液态玻璃 · WebGL 真折射
 * 抓屏流 -> GPU 纹理 -> 位移着色器（折射 + 色散 + 轮廓光），全程 GPU，无逐像素 JS
 */
(function () {
  const cv = document.getElementById('lensGL');
  if (!cv || !window.captureAPI) return;
  if (!/[?&]lens=1/.test(location.search)) return;

  const SIZE = 224;                 // 画布内部分辨率（CSS 上缩放成 112）
  cv.width = SIZE; cv.height = SIZE;

  const vs = `#version 300 es
  in vec2 aPos;
  out vec2 vUv;
  void main(){ vUv = aPos * 0.5 + 0.5; gl_Position = vec4(aPos, 0.0, 1.0); }`;

  const fs = `#version 300 es
  precision highp float;
  in vec2 vUv;
  out vec4 outColor;

  uniform sampler2D uTex;
  uniform vec4  uRect;      // 球在屏幕上的归一化矩形 x,y,w,h
  uniform float uStrength;  // 折射强度
  uniform float uDisp;      // 色散强度

  void main() {
    vec2 p = vUv * 2.0 - 1.0;
    float r = length(p);
    if (r > 1.0) discard;

    // 凸透镜：中心位移为 0，越靠边向内偏折越多
    vec2 dir = p / max(r, 0.0001);
    float mag = pow(r, 1.8);
    vec2 off = -dir * mag * uStrength;

    // 球内 uv -> 屏幕 uv，并按球尺寸缩放偏移
    vec2 suv = uRect.xy + vUv * uRect.zw;
    vec2 d = off * uRect.zw;

    vec3 c;
    c.r = texture(uTex, clamp(suv + d * (1.0 + uDisp), 0.0, 1.0)).r;
    c.g = texture(uTex, clamp(suv + d, 0.0, 1.0)).g;
    c.b = texture(uTex, clamp(suv + d * (1.0 - uDisp), 0.0, 1.0)).b;

    // 边缘轮廓光
    float rim = smoothstep(0.82, 1.0, r);
    c = mix(c, vec3(1.0), rim * 0.75);

    // 内缘轻微压暗，增强球感
    c *= mix(1.0, 0.88, smoothstep(0.55, 1.0, r) * 0.6);

    outColor = vec4(c, 1.0);
  }`;

  function compile(gl, type, src) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }

  let gl, prog, tex, uRect, uStrength, uDisp, quad;
  function initGL() {
    gl = cv.getContext('webgl2', { premultipliedAlpha: false, alpha: true, antialias: false });
    if (!gl) throw new Error('no webgl2');
    prog = gl.createProgram();
    gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, vs));
    gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    gl.useProgram(prog);

    quad = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, quad);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, 1,1]), gl.STATIC_DRAW);
    const aPos = gl.getAttribLocation(prog, 'aPos');
    gl.enableVertexAttribArray(aPos);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

    tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

    uRect = gl.getUniformLocation(prog, 'uRect');
    uStrength = gl.getUniformLocation(prog, 'uStrength');
    uDisp = gl.getUniformLocation(prog, 'uDisp');
    gl.uniform1f(uStrength, 0.16);
    gl.uniform1f(uDisp, 0.045);
  }

  let video, bounds = null, screenInfo = null;

  function rectUV() {
    // 球在窗口内 (24,24) 112x112；换算到整屏归一化 uv
    const b = bounds || { x: 0, y: 0 };
    const s = screenInfo || { width: 1920, height: 1080 };
    const x = (b.x + 24) / s.width;
    const y = (b.y + 24) / s.height;
    const w = 112 / s.width;
    const h = 112 / s.height;
    return [x, 1.0 - y - h, w, h];   // 纹理 v 轴向上
  }

  function draw() {
    if (!gl || !video || video.readyState < 2) return;
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
    gl.viewport(0, 0, cv.width, cv.height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform4fv(uRect, rectUV());
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  (async function start() {
    try {
      initGL();
      const src = await window.captureAPI.source();
      bounds = await window.captureAPI.bounds();
      if (window.petAPI && window.petAPI.onBounds) {
        window.petAPI.onBounds(function (b) { bounds = b; });
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          mandatory: {
            chromeMediaSource: 'desktop',
            chromeMediaSourceId: src.id,
            maxWidth: 1280, maxHeight: 720, maxFrameRate: 20
          }
        }
      });
      video = document.createElement('video');
      video.srcObject = stream;
      video.muted = true;
      video.playsInline = true;
      await video.play();
      screenInfo = src.screen;
      cv.classList.add('on');
      let last = 0;
  (function loop(ts) { if (!ts || ts - last > 55) { last = ts || 0; draw(); } requestAnimationFrame(loop); })();
    } catch (e) {
      if (window.petAPI && window.petAPI.log) window.petAPI.log('lens-gl ' + e.message);
    }
  })();
})();
