/* Coming back to what a search found (#295). What was typed is in no address, so the browser can't open the page again by
   itself: this tab keeps the last search, until it is closed, you sign out or someone else signs in (session.js), and searches again after Back or a
   reload. Without this script the browser asks whether to send the form again. */
(() => {
  const KEY = "tl-search";
  const read = () => { try { return JSON.parse(sessionStorage.getItem(KEY)); } catch { return null; } };
  const keep = (search) => { try { sessionStorage.setItem(KEY, JSON.stringify(search)); } catch { /* this page only */ } };
  const typed = () => {
    const form = document.querySelector("#search .searchbox");
    return { q: form.q.value, person: form.person ? form.person.value : "", account: form.dataset.account || "" };
  };
  const found = () => document.querySelector("#search[data-searched]");

  async function again(search) {
    const form = document.querySelector("#search .searchbox");
    if (!form || form.q.defaultValue || search.account !== (form.dataset.account || "")) return;
    form.q.value = search.q;
    if (form.person) form.person.value = search.person;
    const answer = await fetch("/search", { method: "POST", headers: { "X-Tealeaves-Live": "1" },
      body: new URLSearchParams({ q: search.q, person: search.person, again: "1" }) }).catch(() => null);
    if (answer && answer.status === 401) document.dispatchEvent(new CustomEvent("tl:signed-out"));
    if (!answer || !answer.ok || form.q.value !== search.q) return;  // the words are in the box, to press Search
    const page = new DOMParser().parseFromString(await answer.text(), "text/html").getElementById("search");
    if (!page) return;
    document.getElementById("search").replaceWith(document.adoptNode(page));
    document.dispatchEvent(new CustomEvent("tl:searchbox"));  // a new box, for recent.js
    scrollTo({ top: search.top || 0, behavior: "instant" });
  }

  if (found()) {
    keep(typed());
    history.replaceState(null, "", "/search");  // so that a reload doesn't ask to send the form again
  } else {
    const [came] = performance.getEntriesByType("navigation"), last = read();
    if (last && came && ["back_forward", "reload"].includes(came.type)) again(last);
  }
  addEventListener("pagehide", () => {
    const last = read();
    if (last && found()) keep({ ...last, top: scrollY });
  });
})();
