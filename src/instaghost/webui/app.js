(function () {
  var THEME_KEY = 'instaghost-theme';
  var themeSelect = document.getElementById('theme-select');
  if (themeSelect) {
    var saved = 'system';
    try { saved = localStorage.getItem(THEME_KEY) || 'system'; } catch (e) {}
    if (saved !== 'light' && saved !== 'dark') saved = 'system';
    themeSelect.value = saved;
    themeSelect.addEventListener('change', function () {
      var value = themeSelect.value;
      try {
        if (value === 'system') localStorage.removeItem(THEME_KEY);
        else localStorage.setItem(THEME_KEY, value);
      } catch (e) {}
      if (value === 'system') document.documentElement.removeAttribute('data-theme');
      else document.documentElement.setAttribute('data-theme', value);
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll('form[data-confirm]'), function (form) {
    form.addEventListener('submit', function (event) {
      if (!window.confirm(form.getAttribute('data-confirm'))) event.preventDefault();
    });
  });

  var form = document.getElementById('job-form');
  if (!form) return;

  var countField = document.getElementById('count-field');
  var urlField = document.getElementById('url-field');
  var userField = document.getElementById('username-field');

  function sync() {
    var checked = form.querySelector('input[name=action]:checked');
    var action = checked ? checked.value : 'profile';
    countField.hidden = !(action === 'posts' || action === 'reels');
    urlField.hidden = action !== 'url';
    userField.hidden = action === 'url';
    userField.querySelector('input').required = action !== 'url';
    urlField.querySelector('input').required = action === 'url';
  }

  Array.prototype.forEach.call(form.querySelectorAll('input[name=action]'), function (radio) {
    radio.addEventListener('change', sync);
  });
  sync();

  form.addEventListener('submit', function () {
    document.getElementById('busy').classList.add('show');
  });
})();
