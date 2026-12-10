
/* ===== 收尾补丁 v2：只隐藏重复的确认框，不删容器；注册态校<===== */
(function(){
  /* 1) 安全清理：只处理"再次输入密码"这个 input 本身，绝不删父容<*/
  function tidy(){
    var card = document.getElementById('loginCard');
    if(!card) return;
    var pwds = card.querySelectorAll('input[type="password"]');
    for(var i=2;i<pwds.length;i++){ pwds[i].style.display = 'none'; }
  }
  setInterval(tidy, 400);
  tidy();

  /* 2) 注册态校验（捕获阶段<*/
  var bound = false;
  function isReg(){
    var b = document.getElementById('lgOK'), l = document.getElementById('lgRegLink');
    return ((b && b.textContent || '').indexOf('创建') >= 0) ||
           ((l && l.textContent || '').indexOf('返回登录') >= 0);
  }
  function bind(){
    if(bound) return;
    var card = document.getElementById('loginCard'), ok = document.getElementById('lgOK');
    if(!card || !ok) return;
    ok.addEventListener('click', function(e){
      var ins = card.querySelectorAll('input');
      var acc = (ins[0] && ins[0].value || '').trim();
      var pwd = (ins[1] && ins[1].value || '');
      var msg = document.getElementById('lgMsg');
      function bad(t){ if(msg) msg.textContent = t; e.preventDefault(); e.stopImmediatePropagation(); }
      if(!isReg()) return;                       /* 登录态放行给旧逻辑 */
      if(!acc) return bad('请输入账号');
      if(!/^[A-Za-z][A-Za-z0-9_]{2,19}$/.test(acc)) return bad('账号需字母开头，3-20 位字母/数字/下划线');
      if(!pwd) return bad('请输入密码');
      if(pwd.length < 8 || !/[A-Za-z]/.test(pwd) || !/\d/.test(pwd)) return bad('密码至少 8 位，且含字母和数字');
      if(msg) msg.textContent = '';
    }, true);
    bound = true;
  }
  var t = setInterval(function(){ bind(); if(bound) clearInterval(t); }, 400);
})();
