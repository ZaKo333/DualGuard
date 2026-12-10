
/* 清掉所有不在卡片内的确认密码残留，并保持登录校验生<*/
(function(){
  setInterval(function(){
    var card = document.getElementById('loginCard');
    if(!card) return;
    document.querySelectorAll('#lgPass2,#lgPass2Wrap,#lgP2,#lgP2Wrap').forEach(function(n){
      if(!card.contains(n)) n.remove();
    });
    card.querySelectorAll('#lgPass2Wrap,#lgP2Wrap').forEach(function(n){ n.remove(); });
  }, 350);

  /* 只做登录态校验（注册态不拦） */
  var bound = false;
  function isReg(){
    var b = document.getElementById('lgOK');
    var l = document.getElementById('lgRegLink');
    return ((b && b.textContent || '').indexOf('创建') >= 0) ||
           ((l && l.textContent || '').indexOf('返回登录') >= 0);
  }
  function bind(){
    if(bound) return;
    var card = document.getElementById('loginCard');
    var ok = document.getElementById('lgOK');
    if(!card || !ok) return;
    var ins = card.querySelectorAll('input');
    if(ins.length < 2) return;
    ok.addEventListener('click', function(e){
      if(isReg()) return;                     /* 注册态放<*/
      var a = (ins[0].value || '').trim(), p = ins[1].value || '';
      var msg = document.getElementById('lgMsg');
      function bad(t){ if(msg) msg.textContent = t; e.preventDefault(); e.stopImmediatePropagation(); }
      if(!a) return bad('请输入账号');
      if(!/^[A-Za-z][A-Za-z0-9_]{2,19}$/.test(a)) return bad('账号需字母开头，3-20 位字母/数字/下划线');
      if(!p) return bad('请输入密码');
      if(p.length < 8 || !/[A-Za-z]/.test(p) || !/\d/.test(p)) return bad('密码至少 8 位，且含字母和数字');
      if(msg) msg.textContent = '';
    }, true);
    bound = true;
  }
  var t2 = setInterval(function(){ bind(); if(bound) clearInterval(t2); }, 400);
})();
