
/* 保存即生效：轮询 index.html <Last-Modified，变了就刷新自己 */
(function(){
  var last = null;
  function tick(){
    fetch('/index.html?t=' + Date.now(), {method:'HEAD', cache:'no-store'})
      .then(function(r){
        var m = r.headers.get('last-modified');
        if(last && m && m !== last){ location.reload(); return; }
        last = m;
      }).catch(function(){});
  }
  tick();
  setInterval(tick, 1000);
})();
