
/* 注册不再需要二次确认：隐藏第二密码框并自动同步其值，兼容旧校<*/
(function(){
  function sync(){
    var card = document.getElementById('loginCard');
    if(!card) return;
    var pw = card.querySelectorAll('input[type="password"]');
    for(var i=1;i<pw.length;i++){
      pw[i].style.display = 'none';      /* 藏掉第二及以后的密码<*/
      if(pw[0]) pw[i].value = pw[0].value;
    }
  }
  setInterval(sync, 350);

  document.addEventListener('click', function(e){
    var ok = e.target && e.target.closest && e.target.closest('#lgOK');
    if(!ok) return;
    var card = document.getElementById('loginCard');
    if(!card) return;
    var pw = card.querySelectorAll('input[type="password"]');
    for(var i=1;i<pw.length;i++) pw[i].value = pw[0] ? pw[0].value : '';
  }, true);
})();
