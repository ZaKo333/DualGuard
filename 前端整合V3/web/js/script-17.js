
(function(){
  var mask = document.getElementById('loginMask');
  var card = document.getElementById('loginCard');
  var cap2 = document.getElementById('winctl2');
  if(!mask || !card || !cap2) return;

  function place(){
    if(!mask.classList.contains('on')) return;
    var r = cap2.getBoundingClientRect();
    card.style.top  = Math.round(r.bottom + 8) + 'px';
    var right = Math.round(window.innerWidth - r.right);
    card.style.right = right + 'px';
    card.style.left = 'auto';
  }
  new MutationObserver(place).observe(mask, {attributes:true, attributeFilter:['class']});
  window.addEventListener('resize', place);

  /* 点遮<= 退出登录并回首<*/
  mask.addEventListener('click', function(e){
    if(e.target === mask){
      mask.classList.remove('on');
      localStorage.removeItem('dg_user');
      document.querySelectorAll('.m-item').forEach(function(b,i){ b.classList.toggle('is-on', i===0); });
      var u = document.getElementById('uBtn');
      if(u){ u.textContent = '未登录'; u.title = '点击登录'; }
    }
  });
})();
