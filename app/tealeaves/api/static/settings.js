// The bar at the bottom of a settings section (#224): it counts what changed since the page came, offers to discard it,
// and Save works only when there is something to save, or while a box shows a switch that can't be read, as saving it settles
// that (#655). Without scripts, Save is simply always there.
(function () {
  var form = document.querySelector('form[data-savebar]');
  if (!form) return;
  var bar = form.querySelector('.savebar'), said = bar.querySelector('.unsaved');
  var discard = bar.querySelector('.discard'), save = bar.querySelector('.primary');
  var more = form.querySelector('.when-yes'), dirty = false;

  // The browser keeps what each control started as, so putting a value back is no longer a change.
  function changed(el) {
    if (el.type === 'checkbox' || el.type === 'radio') return el.checked !== el.defaultChecked;
    if (el.options) return [].some.call(el.options, function (o) { return o.selected !== o.defaultSelected; });
    return el.value !== el.defaultValue;
  }
  function update() {
    var names = {};  // by name, so a radio group counts once
    [].forEach.call(form.elements, function (el) { if (el.name && changed(el)) names[el.name] = true; });
    var n = Object.keys(names).length, unread = form.dataset.savebar === 'unread';
    said.textContent = n ? n + ' unsaved change' + (n === 1 ? '.' : 's.') : unread ? 'Not saved as shown.' : 'No unsaved changes.';
    save.disabled = !n && !unread;
    discard.hidden = !n;
    if (n && !dirty) bar.classList.add('rises');
    if (!n) bar.classList.remove('rises');
    dirty = n > 0;
  }
  form.addEventListener('input', update);
  form.addEventListener('change', function (e) {
    update();
    // The settings that show only with Yes slide in when it is chosen, not when a page that has them loads.
    if (more && e.target.name === 'analysis.outside.enabled') more.classList.toggle('opens', e.target.value === 'True');
  });
  discard.addEventListener('click', function () {
    form.reset();
    if (more) more.classList.remove('opens');
    update();
    said.focus();  // the button that had the focus is gone
  });
  window.addEventListener('pageshow', update);  // Back can bring back what was typed
  update();
})();
