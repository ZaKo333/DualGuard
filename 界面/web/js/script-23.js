
  /* 上下 1.8%（按高度），左右取同一像素 */
  (function(){
    var el = document.getElementById('content');
    function fit(){
      var y = Math.round(window.innerHeight * 0.018);
      el.style.top = y + 'px'; el.style.bottom = y + 'px';
      el.style.left = y + 'px'; el.style.right = y + 'px';
    }
    var logo = document.getElementById('logo');
    function place(){
      var y = Math.round(window.innerHeight * 0.018);
      var band = window.innerHeight * 0.10;          // 拖动区下沿（相对窗口<
      logo.style.top = Math.round((band - y) / 2) + 'px';
      /* 菜单位置<CSS 变量计算，无需 JS */









    }
    fit(); place();
    window.addEventListener('resize', function(){ fit(); place(); });
  })();

  /* 边缘缩放 */
  (function(){
    var api = window.shellAPI;
    if (!api || !api.startResize) return;
    var cur = null;
    document.querySelectorAll('.rz').forEach(function(el){
      el.addEventListener('mousedown', function(e){
        e.preventDefault(); e.stopPropagation();
        cur = el.getAttribute('data-dir');
        api.startResize(cur);
      });
    });
    function stop(){ if (!cur) return; cur = null; api.endResize(); }
    window.addEventListener('mouseup', stop);
    window.addEventListener('blur', stop);
  })();

  /* 菜单选中状态由 route-settings.js 的 markOn() 统一维护，
     这里不要再挂一套点击监听：两套并存会让「设置」（只弹面板、不换页）
     把高亮留在齿轮上，和内容区脱节。 */
