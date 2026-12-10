
/* ===== 统一收口：确认密<+ 登录/注册校验 ===== */
(function(){
  function init(){
    var card = document.getElementById('loginCard');
    if(!card || card.dataset.finalWired) return;
    card.dataset.finalWired = '1';

    var ok   = document.getElementById('lgOK');
    var acc  = document.getElementById('lgAcc');
    var pwd  = document.getElementById('lgPass');
    var msg  = document.getElementById('lgMsg');
    var h3   = card.querySelector('h3');
    function isRegMode(){
      var b = document.getElementById('lgOK');
      var l = document.getElementById('lgRegLink');
      var bt = (b && b.textContent || '').indexOf('创建') >= 0;
      var lt = (l && l.textContent || '').indexOf('返回登录') >= 0;
      return bt || lt;
    }

    /* --- 确认密码已彻底移除：不再构建任何“再次输入密码”框 --- */

    /* --- 2. 按钮文案跟随标题切换 --- */
    function sync(){
      var isReg = h3 && h3.textContent.indexOf('创建') >= 0;
      /* 按钮文案对齐 */
      if(ok) ok.textContent = isReg ? '创建账号' : '安全登录';
    }
    if(h3){
      new MutationObserver(sync).observe(h3, {childList:true, characterData:true, subtree:true});
    }
    sync();
    card.addEventListener('click', function(){ setTimeout(sync, 30); }, true);   /* 捕获，先于切<*/

    /* --- 3. 校验：登<+ 注册 都拦（确认密码已移除，只校验账号/密码格式<--- */
    if(ok){
      ok.addEventListener('click', function(e){
        var isReg = isRegMode();
        var a = (acc && acc.value || '').trim();
        var p = (pwd && pwd.value || '');

        function bad(m){ if(msg) msg.textContent = m; e.preventDefault(); e.stopImmediatePropagation(); }

        if(!a) return bad('请输入账号');
        if(!/^[A-Za-z][A-Za-z0-9_]{2,19}$/.test(a))
          return bad('账号需字母开头，3-20 位字母/数字/下划线');
        if(!p) return bad('请输入密码');
        if(p.length < 8 || !/[A-Za-z]/.test(p) || !/\d/.test(p))
          return bad('密码至少 8 位，且同时包含字母和数字');
        if(msg) msg.textContent = '';
      }, true);
    }
  }
  setTimeout(init, 700);
  setInterval(function(){
    var c = document.getElementById('loginCard');
    if(c && !c.dataset.finalWired) init();
  }, 800);
})();
