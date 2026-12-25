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

  // The imports on Chats ask for themselves again while one runs, and htmx swaps the whole section: its htmx-added
  // class would fade the section every 10 seconds. So each row is compared with the one it replaces: a new import
  // fades in with a tint, and one that ends, or its count of new messages, is tinted (#229).
  var imports = null;
  function importRows(section) {
    return [].slice.call(section.querySelectorAll('tr[data-import]'));
  }
  document.addEventListener('htmx:beforeSwap', function (e) {
    if (e.detail.target.id !== 'imports') return;
    imports = {};
    importRows(e.detail.target).forEach(function (row) {
      imports[row.dataset.import] = { status: row.dataset.status, count: row.querySelector('[data-flash]').textContent };
    });
  });
  document.addEventListener('htmx:afterSwap', function (e) {
    if (e.target.id !== 'imports' || !imports) return;
    importRows(e.target).forEach(function (row) {
      var was = imports[row.dataset.import], count = row.querySelector('[data-flash]');
      if (!was) row.classList.add('arrived', 'fresh');
      else if (was.status !== row.dataset.status) row.classList.add('fresh');
      else if (was.count !== count.textContent) count.classList.add('fresh');
    });
    imports = null;
  });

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
