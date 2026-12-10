
(function(){
  /* 演示用的 div 描边 + 名字标签：默认关闭。
     要临时打开：地址后面加 ?dbg=1（例如 index.html?bg=desktop&dbg=1），
     或在控制台执行 localStorage.setItem('dg_dbg_outline','1') 后刷新。 */
  var on = false;
  try {
    on = /(?:^|[?&])dbg=1(?:&|$)/.test(location.search) ||
         localStorage.getItem('dg_dbg_outline') === '1';
  } catch (e) { on = /(?:^|[?&])dbg=1(?:&|$)/.test(location.search); }
  var st = document.getElementById('dbg-div');
  if (!on) { if (st) st.disabled = true; return; }
  if (st) st.disabled = false;

  var all = document.querySelectorAll('div');
  for (var i=0;i<all.length;i++){
    var d = all[i];
    if (d.id === 'topbar') continue;   /* 只跳过 topbar 自身，内部元素照常 */
    var dep = 0, p = d.parentElement;
    while (p) { if (p.tagName === 'DIV') dep++; p = p.parentElement; }
    var cls = 'd' + Math.min(dep, 6);
    d.classList.add(cls);
    if (d.querySelector(':scope > .dbg-lbl')) continue;
    var name = 'div' + (d.id ? '#' + d.id : '');
    var ex = String(d.className).replace(/\bd\d\b/g, '').trim().split(/\s+/).filter(Boolean);
    if (ex.length) name += '.' + ex.join('.');
    var lb = document.createElement('span');
    lb.className = 'dbg-lbl ' + cls;
    lb.textContent = name;
    lb.style.left = (dep * 7) + 'px';
    if (getComputedStyle(d).position === 'static') d.style.position = 'relative';
    d.appendChild(lb);
  }
})();
