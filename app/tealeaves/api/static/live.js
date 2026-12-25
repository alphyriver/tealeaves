/* Keeps a page current while it is open, without reloading it (used by the Status page, and by a question's page
   until its answer comes: data-live-every="off" stops it).

   Every few seconds (data-live-every on .live-note: 10 while the worker is busy, 60 when it is idle) it
   fetches the page again and brings this copy in line with it, keeping every element whose shape is
   unchanged, so a progress bar slides to its new width instead of being redrawn. A figure marked
   data-flash is tinted for a moment when it changes (the "yellow fade", kept to the figure itself), and a section
   or a row with a data-key that wasn't there before fades in (#229).
   Polling pauses while the tab is hidden and catches up when it is shown again. Steps that finish and
   imports that end are said once in a polite live region, not every tick. Elements marked
   data-live-skip (the upload form, the live region) are left alone, as is a <details> element's open state. */
(() => {
  const main = document.querySelector("main");
  const note = () => main.querySelector(".live-note");
  if (!main || !note()) return;
  const say = main.querySelector('[data-key="live-say"]');
  let timer = null;
  let failedAt = null;

  const keyOf = (el) => el.dataset?.key || el.id || "";
  const OURS = ["fresh", "arrived"]; // classes this script adds, which the server's copy never has

  function flash(el) {
    el.classList.remove("fresh");
    void el.offsetWidth; // restart the animation
    el.classList.add("fresh");
  }

  // Make a look like b; returns whether anything changed.
  function morph(a, b) {
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) {
      a.replaceWith(document.importNode(b, true));
      return true;
    }
    if (a.nodeType === Node.TEXT_NODE) {
      if (a.data === b.data) return false;
      a.data = b.data;
      return true;
    }
    if (a.nodeType !== Node.ELEMENT_NODE || a.hasAttribute("data-live-skip")) return false;
    let changed = false;
    const classes = (el) => [...el.classList].filter((c) => !OURS.includes(c)).join(" ");
    for (const { name, value } of b.attributes) {
      if (name === "class") {
        if (classes(a) !== classes(b)) {
          a.className = value + (a.classList.contains("fresh") ? " fresh" : "");
          changed = true;
        }
      } else if (a.getAttribute(name) !== value) {
        a.setAttribute(name, value);
        changed = true;
      }
    }
    for (const { name } of [...a.attributes]) {
      if (b.hasAttribute(name)) continue;
      if (name === "class" && !classes(a)) continue; // only our own
      if (name === "open" && a.nodeName === "DETAILS") continue; // the reader opened it
      a.removeAttribute(name);
      changed = true;
    }
    const ak = [...a.childNodes], bk = [...b.childNodes];
    if (ak.length !== bk.length) {
      const had = new Set(ak.map(keyOf));
      a.replaceChildren(...bk.map((n) => document.importNode(n, true)));
      for (const row of a.children) if (keyOf(row) && !had.has(keyOf(row))) row.classList.add("arrived", "fresh");
      changed = true;
    } else {
      ak.forEach((n, i) => { if (morph(n, bk[i])) changed = true; });
    }
    if (changed && a.hasAttribute("data-flash")) flash(a);
    return changed;
  }

  // Top-level blocks are matched by data-key, so a section that appears or goes away doesn't disturb the rest.
  function sync(next) {
    const old = new Map([...main.children].map((el) => [keyOf(el), el]));
    let prev = null;
    for (const nb of [...next.children]) {
      const key = keyOf(nb);
      let el = key && old.get(key);
      if (el) { morph(el, nb); old.delete(key); } else {
        el = document.importNode(nb, true);
        if (key) el.classList.add("arrived");
      }
      const here = prev ? prev.nextElementSibling : main.firstElementChild;
      if (here !== el) (prev ? prev.after(el) : main.prepend(el));
      prev = el;
    }
    old.forEach((el) => { if (el.tagName !== "SCRIPT") el.remove(); });
  }

  function milestones() {
    const steps = new Map([...main.querySelectorAll("[data-step]")].map((li) => [li.dataset.step, li.dataset.done]));
    const imports = new Map([...main.querySelectorAll("[data-import]")].map((tr) => [tr.dataset.import, tr.dataset.status]));
    return { steps, imports };
  }

  function announce(before, after) {
    const lines = [];
    after.steps.forEach((done, name) => { if (done === "yes" && before.steps.get(name) === "no") lines.push(`${name}: done.`); });
    after.imports.forEach((status, id) => {
      if (before.imports.get(id) === "running" && status !== "running") lines.push(status === "done" ? "An import finished." : "An import stopped.");
    });
    if (lines.length && say) say.textContent = lines.join(" ");
  }

  function schedule() {
    clearTimeout(timer);
    if (note()?.dataset.liveEvery === "off") return; // the page has what it was waiting for (an answer, #68)
    const every = Number(note()?.dataset.liveEvery || 60);
    timer = setTimeout(tick, (failedAt ? Math.max(every, 30) : every) * 1000);
  }

  async function tick() {
    if (document.visibilityState !== "visible") return; // visibilitychange starts it again
    try {
      const res = await fetch(location.href, { credentials: "same-origin", cache: "no-store",
                                               headers: { "X-Tealeaves-Live": "1" } });
      if (res.status === 401) { // signed out: session.js says so, and this page stops refreshing (#6)
        document.dispatchEvent(new CustomEvent("tl:signed-out"));
        return;
      }
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const next = doc.querySelector("main");
      if (!res.ok || !next || !next.querySelector(".live-note")) throw new Error("not this page");
      const before = milestones();
      sync(next);
      announce(before, milestones());
      failedAt = null;
    } catch {
      failedAt = failedAt || new Date();
      const at = failedAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      const n = note();
      if (n) n.textContent = `Couldn't refresh since ${at}; still trying. If this stays, reload the page.`;
    }
    schedule();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") tick(); else clearTimeout(timer);
  });
  schedule();
})();
