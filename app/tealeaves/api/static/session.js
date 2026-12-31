/* When the session ends while a page is open (#6): requests the page makes get 401 instead of the sign-in page.
   The page then stops refreshing, loses most of its colour (its figures aren't current any more), and says so at the
   top, with a link that comes back to this page after signing in. live.js sends "tl:signed-out" too. */
(() => {
  // The last search that this tab keeps (search.js, #295)
  function forgetSearch() { try { sessionStorage.removeItem("tl-search"); } catch { /* it kept none */ } }
  document.addEventListener("submit", (e) => { if (e.target.matches(".sign-out")) forgetSearch(); });
  let shown = false;
  function signedOut() {
    if (shown) return;
    shown = true;
    document.body.classList.add("signed-out");
    forgetSearch();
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
