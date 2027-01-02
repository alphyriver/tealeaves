/* Coming back to what a search found (#295). What was typed is in no address, so the browser can't open the page again by
   itself: this tab keeps the last search, until it is closed, you sign out or someone else signs in (session.js), and searches again after Back or a
   reload. Without this script the browser asks whether to send the form again.

   And what is close in meaning, when the search model hadn't answered by the time the page came: it is asked for here and goes below
   everything else, so nothing moves. Without this script the page has what the words found. */
(() => {
  const KEY = "tl-search";
  const read = () => { try { return JSON.parse(sessionStorage.getItem(KEY)); } catch { return null; } };
  const keep = (search) => { try { sessionStorage.setItem(KEY, JSON.stringify(search)); } catch { /* this page only */ } };
  const typed = () => {
    const form = document.querySelector("#search .searchbox");
    const year = document.querySelector("#years [aria-pressed=true]");
    return { q: form.q.value, person: form.person ? form.person.value : "", year: year ? year.value : "", account: form.dataset.account || "" };
  };
  const found = () => document.querySelector("#search[data-searched]");

  async function again(search) {
    const form = document.querySelector("#search .searchbox");
    if (!form || form.q.defaultValue || search.account !== (form.dataset.account || "")) return;
    form.q.value = search.q;
    if (form.person) form.person.value = search.person;
    const answer = await fetch("/search", { method: "POST", headers: { "X-Tealeaves-Live": "1" },
      body: new URLSearchParams({ q: search.q, person: search.person, year: search.year || "", again: "1" }) }).catch(() => null);
    if (answer && answer.status === 401) document.dispatchEvent(new CustomEvent("tl:signed-out"));
    if (!answer || !answer.ok || form.q.value !== search.q) return;  // the words are in the box, to press Search
    const page = new DOMParser().parseFromString(await answer.text(), "text/html").getElementById("search");
    if (!page) return;
    document.getElementById("search").replaceWith(document.adoptNode(page));
    document.dispatchEvent(new CustomEvent("tl:searchbox"));  // a new box, for recent.js
    scrollTo({ top: search.top || 0, behavior: "instant" });
    meaning();
  }

  async function meaning() {
    const place = document.querySelector("#search [data-ask]");
    if (!place) return;
    const says = place.querySelector("[role=status]"), until = Date.now() + 30000;
    const asked = new URLSearchParams({ ask: place.dataset.ask, person: place.dataset.person, year: place.dataset.year,
      shown: [...document.querySelectorAll("#search [data-conversation]")].map((c) => c.dataset.conversation).join(",") });
    place.hidden = false;
    says.textContent = "Looking for what is close in meaning\u2026";
    while (Date.now() < until) {
      await new Promise((done) => setTimeout(done, 400));
      if (!place.isConnected) return;
      const answer = await fetch("/search/meaning", { method: "POST", headers: { "X-Tealeaves-Live": "1" }, body: asked }).catch(() => null);
      if (answer && answer.status === 202) continue;
      if (answer && answer.status === 401) document.dispatchEvent(new CustomEvent("tl:signed-out"));
      if (!answer || answer.status !== 200) break;
      const found = new DOMParser().parseFromString(await answer.text(), "text/html").querySelector("section");
      if (!found) break;
      place.append(document.adoptNode(found));
      const many = found.querySelectorAll("[data-conversation]").length;
      says.textContent = `${many} ${many === 1 ? "conversation" : "conversations"} close in meaning.`;
      says.className = "visually-hidden";  // the heading says it to those who see it
      return;
    }
    place.remove();
  }

  meaning();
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
