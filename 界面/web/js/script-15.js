
(function(){
  var mask = document.getElementById('loginMask');
  var content = document.getElementById('content');
  if(!mask || !content) return;

  function fit(){
    var r = content.getBoundingClientRect();
    mask.style.left   = (r.left + 1) + 'px';
    mask.style.top    = (r.top  + 1) + 'px';
    mask.style.width  = (r.width  - 2) + 'px';
    mask.style.height = (r.height - 2) + 'px';
    mask.style.right  = 'auto';
    mask.style.bottom = 'auto';
  }
  fit();
  window.addEventListener('resize', fit);
  new MutationObserver(fit).observe(mask, {attributes:true, attributeFilter:['class']});
})();
