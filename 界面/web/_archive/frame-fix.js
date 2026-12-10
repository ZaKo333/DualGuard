/* 内容板几何兜底 + 顶部拖拽条 */
(function () {
  function apply() {
    var el = document.getElementById('authScreen') || document.querySelector('.app');
    if (el) {
      var s = el.style;
      s.setProperty('border-radius', '20px', 'important');
      s.setProperty('position', 'fixed', 'important');
      s.setProperty('top', '10px', 'important');
      s.setProperty('left', '10px', 'important');
      s.setProperty('right', '10px', 'important');
      s.setProperty('bottom', '10px', 'important');
      s.setProperty('width', 'auto', 'important');
      s.setProperty('height', 'auto', 'important');
      s.setProperty('min-height', '0', 'important');
      s.setProperty('max-height', 'none', 'important');
      s.setProperty('margin', '0', 'important');
      s.setProperty('overflow', 'auto', 'important');
    }
    if (!document.getElementById('dragStrip')) {
      var d = document.createElement('div');
      d.id = 'dragStrip';
      d.style.cssText = 'position:fixed;top:0;left:0;right:0;height:0;pointer-events:none;z-index:0';
      document.body.appendChild(d);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', apply);
  else apply();
})();