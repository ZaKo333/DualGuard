
  (function(){
    var b = document.querySelector('#winctl button[data-act="max"]');
    if (!b) return;
    var isMax = false;
    b.addEventListener('click', function(){
      isMax = !isMax;
      b.textContent = isMax ? '❐' : '□';
      b.title = isMax ? '还原' : '最大化';
    });
  })();
