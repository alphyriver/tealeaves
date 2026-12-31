/* When the session ends while a page is open (#6): requests the page makes get 401 instead of the sign-in page.
   The page then stops refreshing, loses most of its colour (its figures aren't current any more), and says so at the
   top, with a link that comes back to this page after signing in. live.js sends "tl:signed-out" too. */
(() => {
  // What this tab keeps, the last search (search.js, #295) and the selected rows (selection.js), belongs to one account. It goes
  // when they sign out, and when a page is another account's. Back can bring up a page from before that, which the browser kept:
  // it is asked for again, before it shows.
  const WHOSE = "tl-account", mine = document.currentScript.dataset.account;
  const whose = () => { try { return sessionStorage.getItem(WHOSE); } catch { return null; } };
  function forget() { try { sessionStorage.clear(); } catch { /* it kept nothing */ } }
  function askAgain() { document.documentElement.hidden = true; location.reload(); }
  if (whose() !== mine) {
    if (performance.getEntriesByType("navigation")[0]?.type === "back_forward") askAgain();
    else { forget(); try { sessionStorage.setItem(WHOSE, mine); } catch { /* it keeps nothing */ } }
  }
  addEventListener("pageshow", (e) => { if (e.persisted && whose() !== mine) askAgain(); });
  document.addEventListener("submit", (e) => { if (e.target.matches(".sign-out")) forget(); });
  let shown = false;
  function signedOut() {
    if (shown) return;
    shown = true;
    document.body.classList.add("signed-out");
    forget();
    // A switch saves as it is pressed, and nothing is saved from here on (#343).
    document.querySelectorAll("[role=switch]").forEach((el) => { el.checked = el.defaultChecked; el.disabled = true; });
    const bar = document.createElement("div");
    bar.className = "signed-out-bar";
    bar.setAttribute("role", "status");
    const words = document.createElement("span");
    words.textContent = "You've been signed out, so this page stopped updating.";
    const link = document.createElement("a");
    link.href = "/sign-in?next=" + encodeURIComponent(location.pathname + location.search);
    link.textContent = "Sign in again";
    bar.append(words, link);
    document.querySelector(".skip").after(bar);  // the way past the menu stays the first thing Tab comes to
  }
  document.addEventListener("tl:signed-out", signedOut);
  document.addEventListener("htmx:beforeRequest", (e) => { if (shown) e.preventDefault(); });
  document.addEventListener("htmx:configRequest", (e) => { e.detail.headers["X-Tealeaves-Live"] = "1"; });
  document.addEventListener("htmx:responseError", (e) => { if (e.detail.xhr.status === 401) signedOut(); });
})();
