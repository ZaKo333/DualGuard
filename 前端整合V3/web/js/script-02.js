
/* 注册全权接管：不再让旧代码参与，彻底消除"请再次输入密< */
(function(){
  function regMode(){
    var b=document.getElementById('lgOK'), l=document.getElementById('lgRegLink');
    return ((b&&b.textContent||'').indexOf('创建')>=0) || ((l&&l.textContent||'').indexOf('返回登录')>=0);
  }
  document.addEventListener('click', function(e){
    var ok = e.target && e.target.closest && e.target.closest('#lgOK');
    if(!ok) return;
    if(!regMode()) return;                 /* 登录态交给原逻辑 */
    var card = document.getElementById('loginCard');
    if(!card) return;

    e.preventDefault(); e.stopImmediatePropagation();   /* 掐断旧校<*/

    var ins = card.querySelectorAll('input');
    var acc = (ins[0] && ins[0].value || '').trim();
    var pwd = (ins[1] && ins[1].value || '');
    var msg = document.getElementById('lgMsg');
    function bad(t){ if(msg) msg.textContent = t; }

    if(!acc) return bad('请输入账号');
    if(!/^[A-Za-z][A-Za-z0-9_]{2,19}$/.test(acc)) return bad('账号需字母开头，3-20 位字母/数字/下划线');
    if(pwd.length < 8 || !/[A-Za-z]/.test(pwd) || !/\d/.test(pwd)) return bad('密码至少 8 位，且含字母和数字');

    /* 通过：直接建<*/
    localStorage.setItem('dg_user', acc);
    localStorage.setItem('dg_role', 'user');
    if(msg) msg.textContent = '';
    var mask = document.getElementById('loginMask');
    if(mask) mask.classList.remove('on');
    var u = document.getElementById('uBtn');
    if(u){ u.textContent = acc; u.title = '账户资料'; }
  }, true);
})();
