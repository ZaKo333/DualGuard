
  (function(){
    var api = window.shellAPI || {};
    var b = document.querySelector('#winctl button[data-act="max"]');
    if (!b) return;
    function paint(state){
      var isMax = (state === 'max');
      b.textContent = isMax ? '\u2750' : '\u25A1';
      b.title = isMax ? '\u8FD8\u539F' : '\u6700\u5927\u5316';
    }
    b.addEventListener('click', function(){ if (api.toggleMax) api.toggleMax(); });
    if (api.onWinState) api.onWinState(paint);
  })();
