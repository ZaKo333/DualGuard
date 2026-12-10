
(function(){
  var cap2 = document.getElementById('winctl2');
  if(!cap2) return;
  cap2.innerHTML =
    '<span id="uAvatar"><svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6 8-6s8 2 8 6"/></svg></span>' +
    '<button id="uBtn" type="button">未登</button>';

  var mask = document.createElement('div');
  mask.id = 'loginMask';
  mask.innerHTML =
    '<div id="loginCard">' +
      '<h3>欢迎回来</h3>' +
      '<p>使用分析员或管理员账号登录，系统将自动进入对应的工作区</p>' +
      '<label>账号</label><input id="lgUser" placeholder="请输入账号，如 analyst" autocomplete="off">' +
      '<label>密码</label><input id="lgPass" type="password" placeholder="请输入登录密码" />' +
      '<div id="lgMsg"></div>' +
      '<div class="row"><button id="lgCancel" type="button">取消</button><button id="lgOK" type="button">安全登录</button></div>' +
    '</div>';
  document.body.appendChild(mask);

  var btn = document.getElementById('uBtn');
  var msg = document.getElementById('lgMsg');
  var name = localStorage.getItem('dg_user') || '';

  function paint(){
    btn.textContent = name ? name : '未登录';
    btn.title = name ? ('已登录：' + name) : '点击登录';
  }
  paint();

  btn.addEventListener('click', function(){
    msg.textContent = '';
    document.getElementById('lgUser').value = name || '';
    mask.classList.add('on');
    setTimeout(function(){ document.getElementById('lgUser').focus(); }, 30);
  });
  document.getElementById('lgCancel').onclick = function(){ mask.classList.remove('on'); };
  mask.addEventListener('click', function(e){ if(e.target === mask) mask.classList.remove('on'); });
  document.addEventListener('keydown', function(e){ if(e.key === 'Escape') mask.classList.remove('on'); });

  document.getElementById('lgOK').onclick = function(){
    var u = document.getElementById('lgUser').value.trim();
    var p = document.getElementById('lgPass').value;
    if(!u){ msg.textContent = '请输入账号'; return; }
    if(!p){ msg.textContent = '请输入密码'; return; }
    name = u;
    localStorage.setItem('dg_user', name);
    paint();
    mask.classList.remove('on');
    document.getElementById('lgPass').value = '';
  };
})();
