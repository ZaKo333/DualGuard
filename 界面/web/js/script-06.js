
/* 每次打开弹窗都回到「登录态」，避免上次的注册态残<*/
(function(){
  var mask = document.getElementById('loginMask');
  if(!mask) return;
  new MutationObserver(function(){
    if(!mask.classList.contains('on')) return;
    setTimeout(function(){
      var l = document.getElementById('lgRegLink');
      if(l && (l.textContent||'').indexOf('返回登录') >= 0){
        l.click();          /* 触发一次切回登<*/
      }
      var msg = document.getElementById('lgMsg');
      if(msg) msg.textContent = '';
    }, 60);
  }).observe(mask, {attributes:true, attributeFilter:['class']});
})();
