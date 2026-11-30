(function () {
  var theme = 'system';
  try { theme = localStorage.getItem('instaghost-theme') || 'system'; } catch (e) {}
  if (theme === 'light' || theme === 'dark') document.documentElement.setAttribute('data-theme', theme);
})();
