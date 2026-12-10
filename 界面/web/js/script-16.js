
(function(){
  var mask = document.getElementById('loginMask');
  var card = document.getElementById('loginCard');
  if(!mask || !card) return;

  /* 注册入口 */
  if(!document.getElementById('lgRegRow')){
    var row = document.createElement('div');
    row.id = 'lgRegRow';
    row.innerHTML = '<span class="lgRegTip">还没有账号？</span><a id="lgRegLink">申请注册</a>';
    card.appendChild(row);
  }
  var regMode = false, prevActive = null;
  var h3 = card.querySelector('h3'), p = card.querySelector('p'), okBtn = document.getElementById('lgOK');
  var regLink = document.getElementById('lgRegLink');
  var regTip = document.querySelector('#lgRegRow .lgRegTip');

  regLink.onclick = function(){
    regMode = !regMode;
    if(regMode){
      h3.textContent = '创建账号';
      p.textContent = '自助注册默认获得普通用户权限，管理员权限需系统管理员授予。';
      okBtn.textContent = '创建账号';
      regLink.textContent = '返回登录';
      if(regTip) regTip.textContent = '已有账号？';
    } else {
      h3.textContent = '欢迎回来';
      p.textContent = '使用分析员或管理员账号登录，系统将自动进入对应的工作区。';
      okBtn.textContent = '安全登录';
      regLink.textContent = '申请注册';
      if(regTip) regTip.textContent = '还没有账号？';
    }
  };

  /* 记住打开时的页面，关闭时还原 */
  new MutationObserver(function(){
    if(mask.classList.contains('on') && !prevActive){
      var cur = document.querySelector('.m-item.is-on');
      if(cur) prevActive = cur.getAttribute('data-label');
    }
  }).observe(mask, {attributes:true, attributeFilter:['class']});

  document.getElementById('lgCancel').addEventListener('click', restore);
  mask.addEventListener('click', function(e){ if(e.target === mask) restore(); });

  function restore(){
    mask.classList.remove('on');
    if(prevActive){
      document.querySelectorAll('.m-item').forEach(function(b){
        b.classList.toggle('is-on', b.getAttribute('data-label') === prevActive);
      });
    }
    prevActive = null;
  }
})();
