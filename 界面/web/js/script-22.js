
  (function(){
    var api = window.shellAPI || {};
    function go(a){
      try{
        if (a==='min')   { (api.minimize || api.min || function(){})(); }
        if (a==='max')   { (api.toggleMax || api.maximize || function(){})(); }
        if (a==='close') { (api.close || function(){})(); }
      }catch(e){ console.log('winctl err', e); }
    }
    document.querySelectorAll('#winctl button').forEach(function(b){
      b.addEventListener('click', function(){ go(b.dataset.act); });
    });
  })();
