
(function(){
  var mask = document.getElementById('loginMask');
  var card = document.getElementById('loginCard');
  var cap2 = document.getElementById('winctl2');
  if(!mask || !card || !cap2) return;

  var panel = mask.querySelector('.lgPanel');
  if(!panel){ panel = document.createElement('div'); panel.className='lgPanel'; mask.appendChild(panel); }

  function frameW(){
    var v = getComputedStyle(document.documentElement).getPropertyValue('--frame').trim();
    var n = parseFloat(v); return isNaN(n) ? 18 : n;
  }
  function fit(){
    var inner = window.innerWidth, innerH = window.innerHeight;
    var fw = frameW() + 1, off = fw + frameW();
    panel.style.left   = off + 'px';
    panel.style.top    = off + 'px';
    panel.style.width  = (inner  - off - fw) + 'px';
    panel.style.height = (innerH - off - fw) + 'px';

    if(mask.classList.contains('on')){
      var r = cap2.getBoundingClientRect();
      card.style.top   = Math.round(r.bottom + 8 + frameW()*3) + 'px';
      card.style.right = Math.round(inner - r.right) + 'px';
      card.style.left  = 'auto';
    }
  }
  fit();
  window.addEventListener('resize', fit);
  new MutationObserver(fit).observe(mask, {attributes:true, attributeFilter:['class']});

  /* 点灰板空<= 关闭 */
  panel.addEventListener('click', function(e){
    if(e.target !== panel) return;
    mask.classList.remove('on');
  });
})();
