
(function(){
  var mask = document.getElementById('loginMask');
  var card = document.getElementById('loginCard');
  var cap2 = document.getElementById('winctl2');
  if(!mask || !card || !cap2) return;

  function frameW(){
    var v = getComputedStyle(document.documentElement).getPropertyValue('--frame').trim();
    var n = parseFloat(v);
    return isNaN(n) ? 18 : n;
  }
  function fitMask(){
    var fw  = frameW() + 1;          /* 距亚克力内沿 1px */
    var off = fw + frameW();         /* 再下</ 右移一个边框宽<*/
    mask.style.left   = off + 'px';
    mask.style.top    = off + 'px';
    mask.style.width  = (window.innerWidth  - off - fw) + 'px';
    mask.style.height = (window.innerHeight - off - fw) + 'px';
    mask.style.right  = 'auto';
    mask.style.bottom = 'auto';
  }
  function fitCard(){
    if(!mask.classList.contains('on')) return;
    var r = cap2.getBoundingClientRect();
    var mr = mask.getBoundingClientRect();
    card.style.top   = Math.round(r.bottom + frameW() * 3 + 3) + 'px';   /* 下移 3 个边框宽 + 3px */
    card.style.right = Math.round(window.innerWidth - r.right) + 'px';
    card.style.left  = 'auto';
  }
  function both(){ fitMask(); fitCard(); }
  both();
  window.addEventListener('resize', both);
  new MutationObserver(both).observe(mask, {attributes:true, attributeFilter:['class']});
})();
