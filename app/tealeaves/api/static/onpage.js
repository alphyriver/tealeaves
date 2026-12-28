// On this page (#225). base.html's pages work without it: the list and the folds are open and the links are plain.
// A page that uses it loads this after its content.
(function () {
  // Folded on a screen narrower than data-fold-below, open on a wider one, as the menu is (page.js).
  document.querySelectorAll('details[data-fold-below]').forEach(function (fold) {
    var narrow = matchMedia('(max-width: ' + fold.dataset.foldBelow + 'px)');
    if (narrow.matches) fold.open = false;
    narrow.addEventListener('change', function () { fold.open = !narrow.matches; });
  });

  // A link to something in a closed fold, or to a section whose content is folded, opens it.
  function reveal(hash) {
    var target = hash.length > 1 && document.getElementById(hash.slice(1));
    if (!target) return null;
    for (var fold = target.closest('details'); fold; fold = fold.parentElement.closest('details')) fold.open = true;
    var own = target.querySelector(':scope > details.phonefold');
    if (own) own.open = true;
    return target;
  }
  addEventListener('hashchange', function () { reveal(location.hash); });
  var arrived = reveal(location.hash);
  if (arrived) arrived.scrollIntoView();

  // Where you are: the last section whose top has passed the upper third of the screen. At the foot of the page the
  // short last ones never get there, so the one the address names counts while it is in view.
  var links = [].slice.call(document.querySelectorAll('.onpage a'));
  if (!links.length) return;
  function targetOf(link) { return document.getElementById(link.hash.slice(1)); }
  var waiting = false;
  function mark() {
    waiting = false;
    var here = null;
    links.forEach(function (link) {
      if (targetOf(link).getBoundingClientRect().top <= innerHeight / 3) here = link;
    });
    if (scrollY > 0 && innerHeight + scrollY >= document.documentElement.scrollHeight - 2) {
      var named = links.filter(function (link) { return link.hash === location.hash; })[0];
      here = named && targetOf(named).getBoundingClientRect().top >= 0 ? named : links[links.length - 1];
    }
    links.forEach(function (link) {
      if (link === here) link.setAttribute('aria-current', 'location'); else link.removeAttribute('aria-current');
    });
  }
  function soon() { if (!waiting) { waiting = true; requestAnimationFrame(mark); } }
  addEventListener('scroll', soon, { passive: true });
  addEventListener('resize', soon);
  addEventListener('hashchange', soon);
  links.forEach(function (link) {
    link.addEventListener('click', function () { reveal(link.hash); soon(); });  // the same link again fires no hashchange
  });
  mark();
})();
