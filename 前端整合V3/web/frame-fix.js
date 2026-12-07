/* 内容板几何兜底 + 顶部拖拽条 */
(function () {
  function apply() {
    var el = document.getElementById('authScreen') || document.querySelector('.app');
    if (el) {
      var s = el.style;
      s.setProperty('border-radius', '16px', 'important');
      s.setProperty('position', 'fixed', 'important');
      s.setProperty('top', '14px', 'important');
      s.setProperty('left', '14px', 'important');
      s.setProperty('right', '14px', 'important');
      s.setProperty('bottom', '14px', 'important');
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
      document.body.appendChild(d);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', apply);
  else apply();
})();