
/* 已登录时点胶<<个人资料卡（不弹登录卡） */
(function(){
  var ADM = 'Mon3tr';
  function role(){ return localStorage.getItem('dg_role') === 'admin' ? '管理员' : '普通用户'; }
  function logged(){ return !!localStorage.getItem('dg_user'); }

  function buildCard(){
    if(document.getElementById('profileCard')) return;
    var d = document.createElement('div');
    d.id = 'profileCard';
    d.style.cssText = 'position:fixed;width:280px;padding:18px 20px 16px;background:#fff;border-radius:18px;' +
      'box-shadow:0 18px 48px -20px rgba(10,14,25,.35),0 2px 8px rgba(10,14,25,.08);z-index:100000;' +
      'font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;color:#20242c;';
    d.innerHTML = '<div style="font-size:16px;font-weight:600;margin-bottom:2px" id="pfName"></div>' +
      '<div style="font-size:12px;color:#8b8f98;margin-bottom:14px">当前身份<b id="pfRole"></b></div>' +
      '<div style="display:flex;gap:8px">' +
      '<button id="pfSwitch" style="flex:1;height:38px;border:1px solid #e3e5e9;background:#fff;' +
      'border-radius:10px;font:500 13px/1 inherit;color:#2b2f36;cursor:pointer">切换用户</button>' +
      '<button id="pfOut" style="flex:1;height:38px;border:1px solid #e6e3dc;background:#faf9f6;' +
      'border-radius:10px;font:500 13px/1 inherit;color:#c0392b;cursor:pointer">退出登录</button>' +
      '</div>';
    document.body.appendChild(d);
    d.querySelector('#pfSwitch').addEventListener('click', function(){
      d.classList.remove('on');
      var mask = document.getElementById('loginMask');
      if(!mask) return;
      var l = document.getElementById('lgRegLink');
      if(l && (l.textContent||'').indexOf('返回登录') >= 0) l.click();   /* 回到登录<*/
      var msg = document.getElementById('lgMsg')
      if(msg) msg.textContent = '';
      var card = document.getElementById('loginCard');
      if(card){
        var ins = card.querySelectorAll('input');
        for(var i=0;i<ins.length;i++) ins[i].value = '';
      }
      mask.classList.add('on');
      setTimeout(function(){
        var acc = document.getElementById('lgAcc');
        if(acc) acc.focus();
      }, 80);
    });
    d.querySelector('#pfOut').addEventListener('click', function(){
      localStorage.removeItem('dg_user');
      localStorage.removeItem('dg_role');
      d.classList.remove('on');
      var u = document.getElementById('uBtn');
      if(u){ u.textContent = '未登录'; u.title = '点击登录'; }
    });
  }
  buildCard();

  /* 胶囊点击：已登录则拦下来，改开资料<*/
  document.addEventListener('click', function(e){
    var cap = e.target && e.target.closest && e.target.closest('#winctl2');
    if(!cap) return;
    if(!logged()) return;               /* 未登录交给原登录逻辑 */
    e.preventDefault();
    e.stopImmediatePropagation();

    var card = document.getElementById('profileCard');
    document.getElementById('pfName').textContent = localStorage.getItem('dg_user') || '';
    document.getElementById('pfRole').textContent = role();

    var r = cap.getBoundingClientRect();
    card.style.top = Math.round(r.bottom + 12) + 'px';
    var w = card.offsetWidth || 280;
    var ccx = (r.left + r.right) / 2;           /* 胶囊中心 */
    card.style.left = Math.round(ccx - w / 2) + 'px';
    card.style.right = 'auto';
    card.classList.add('on');

    var mask = document.getElementById('loginMask');
    if(mask) mask.classList.remove('on');   /* 关掉可能开着的登录卡 */
  }, true);

  /* 点别处关资料<*/
  document.addEventListener('mousedown', function(e){
    var card = document.getElementById('profileCard');
    if(!card || !card.classList.contains('on')) return;
    if(card.contains(e.target)) return;
    if(e.target.closest && e.target.closest('#winctl2')) return;
    card.classList.remove('on');
  }, true);

  /* 文案：登录后只显示用户名 */
  var t = setInterval(function(){
    var u = document.getElementById('uBtn');
    var name = localStorage.getItem('dg_user');
    if(u && name && u.textContent !== name){ u.textContent = name; u.title = '账户资料'; }
    if(u && !name && u.textContent !== '未登录'){ u.textContent = '未登录'; u.title = '点击登录'; }
  }, 800);
})();
