// Progressive enhancement: selects marked data-auto submit on change.
document.documentElement.classList.add('js');
document.addEventListener('change', function (ev) {
  var el = ev.target;
  if (el.matches && el.matches('select[data-auto]')) { el.form.submit(); }
});
