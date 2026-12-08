
(function(){
  var card = document.getElementById('loginCard');
  var cap2 = document.getElementById('winctl2');
  var mask = document.getElementById('loginMask');
  if(!card || !cap2 || !mask) return;

  var panel = mask.querySelector('.lgPanel');

  function frameW(){
    var v = getComputedStyle(document.documentElement).getPropertyValue('--frame').trim();
    var n = parseFloat(v); return isNaN(n) ? 18 : n;
  }

  function place(){
    var fw = frameW(), W = window.innerWidth, H = window.innerHeight;
    /* 灰板内缩：左 2 框、上 2 框、右 3 框、下 3 <*/
    if(panel){
      /* 覆盖窗口：左右各内缩 2.5px、上下各 3px，上下左右居<*/
      panel.style.setProperty('position', 'fixed', 'important');
      panel.style.setProperty('width',  (W - 5) + 'px', 'important');
      panel.style.setProperty('height', (H - 6) + 'px', 'important');
      panel.style.setProperty('left',   ((W - 5) / 2 + 2.5) + 'px', 'important');
      panel.style.setProperty('top',    ((H - 6) / 2 + 2.5) + 'px', 'important');
      panel.style.setProperty('right',  'auto', 'important');
      panel.style.setProperty('bottom', 'auto', 'important');
      panel.style.setProperty('transform', 'translate(-50%, -50%)', 'important');
      panel.style.setProperty('margin', '0', 'important');
      panel.style.setProperty('border-radius', '23px', 'important');
    }
    /* 卡片：贴在胶囊正下方，窗口坐<*/
    var r = cap2.getBoundingClientRect();
    card.style.setProperty('position', 'fixed', 'important');
    card.style.setProperty('top',   Math.round(r.bottom + 12) + 'px', 'important');
    var cw = card.getBoundingClientRect().width || 280;
    var cx = (r.left + r.right) / 2;
    card.style.setProperty('left', Math.round(cx - cw / 2) + 'px', 'important');
    card.style.setProperty('right','auto', 'important');
    card.style.setProperty('bottom','auto', 'important');
  }
  place();
  window.addEventListener('resize', place);
  new MutationObserver(place).observe(mask, {attributes:true, attributeFilter:['class']});
})();
