
  /* 兜底：整块胶囊任何位置点击都开登录 */
  (function(){
    var cap = document.getElementById('winctl2');
    var mask = document.getElementById('loginMask');
    if(!cap || !mask) { console.log('[login] missing', !!cap, !!mask); return; }
    cap.style.webkitAppRegion = 'no-drag';
    cap.style.pointerEvents = 'auto';
    cap.addEventListener('mousedown', function(e){ e.stopPropagation(); }, true);
    cap.addEventListener('click', function(e){
      e.stopPropagation();
      document.getElementById('lgMsg').textContent = '';
      var u = document.getElementById('lgUser');
      u.value = localStorage.getItem('dg_user') || '';
      mask.classList.add('on');
      setTimeout(function(){ u.focus(); }, 30);
    });
  })();
