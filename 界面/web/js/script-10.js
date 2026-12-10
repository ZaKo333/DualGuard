
/* 保存即生效：轮询 index.html <Last-Modified，变了就刷新自己 */
(function(){
  // 只在 http(s) 预览（127.0.0.1:8011 那种）下轮询。
  // 打包后页面是 file://，这条会退化成 file:///D:/index.html，每秒一次 404，
  // 除了刷满控制台没有任何作用。
  if (location.protocol === 'file:') return;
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
