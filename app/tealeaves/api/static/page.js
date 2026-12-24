// What used to be inline scripts and onsubmit attributes, so the pages can say script-src 'self' (#6).
// base.html loads this right after the contents, before <main>.
(function () {
  // The contents start closed on a phone. The element is already there, so this runs before the first paint.
  var contents = document.getElementById('contents');
  if (contents && matchMedia('(max-width: 760px)').matches) contents.open = false;

  // A form with data-confirm asks first. Capture phase, so a "Cancel" stops the submit before anything else sees it.
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (form.dataset && form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      e.preventDefault();
      e.stopPropagation();
    }
  }, true);

  // A person's Together chart: a click on a month opens Add event with that month filled in.
  document.addEventListener('DOMContentLoaded', function () {
    var box = document.getElementById('add-event');
    if (!box) return;
    document.querySelectorAll('#together .mirror span[data-start]').forEach(function (col) {
      col.title = col.dataset.label + ': click to add a life event';
      col.addEventListener('click', function () {
        box.open = true;
        box.querySelector('input[name=at]').value = col.dataset.start;
        box.querySelector('[data-when]').textContent = 'Add an event in ' + col.dataset.label + '.';
        box.querySelector('input[name=text]').focus();
      });
    });
  });
})();
