// Runs before first paint so the window never flashes the wrong theme.
// The saved choice arrives on the URL (?theme=auto|light|sepia|dark|matrix) from the host program.
(function () {
  'use strict';
  var allowed = ['auto', 'light', 'sepia', 'dark', 'matrix'];
  var pref = new URLSearchParams(location.search).get('theme');
  if (allowed.indexOf(pref) < 0) pref = 'auto';
  var systemDark = window.matchMedia('(prefers-color-scheme: dark)');

  var api = window.__mdrTheme = {
    order: allowed,
    pref: pref,
    effective: 'light',
    apply: function (next) {
      api.pref = next;
      api.effective = next === 'auto' ? (systemDark.matches ? 'dark' : 'light') : next;
      document.documentElement.dataset.theme = api.effective;
    }
  };
  systemDark.addEventListener('change', function () { if (api.pref === 'auto') api.apply('auto'); });
  api.apply(pref);
})();
