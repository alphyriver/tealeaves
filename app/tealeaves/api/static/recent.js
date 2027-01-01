/* The account's last searches under the search box (#295). They are in no page's source: this asks for them each time the list
   opens, as they may have been deleted in another tab or by a Forget, narrows them here while you type, and lets go of them when
   it shuts. With nothing to show it stays shut.

   The box keeps the focus. Around it is a combobox with a grid (ARIA Authoring Practices, "Editable Combobox with Grid Popup"),
   as a row has two things: the search, and Remove. No row is chosen by itself, so Enter searches what was typed. */
(() => {
  const LIVE = { "X-Tealeaves-Live": "1" };
  let box = null, form, popup, grid, note, said;
  let list = null, ended = false;  // list: as it was when the list opened
  let asking = null;  // the question under way, for the list to open with
  let at = null;  // the cell that is chosen, as [row, column]

  const make = (tag, attributes = {}, text = "") => {
    const el = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    el.textContent = text;
    return el;
  };
  const folded = (text) => text.normalize("NFC").toLowerCase().split(/\s+/).join(" ").trim();

  function begin() {
    const found = document.getElementById("search-q");
    if (!found || found === box || ended) return;
    if (box) close();
    box = found;
    form = box.form;
    popup = make("div", { class: "recent", hidden: "" });
    note = make("p", { class: "key" });
    grid = make("div", { role: "grid", id: "recent-grid", "aria-label": "Recent searches" });
    said = make("p", { class: "visually-hidden", role: "status" });
    popup.append(note, grid);
    box.after(popup, said);
    for (const [name, value] of Object.entries({ role: "combobox", "aria-autocomplete": "list", "aria-haspopup": "grid",
      "aria-expanded": "false", "aria-controls": "recent-grid" })) box.setAttribute(name, value);
    box.addEventListener("click", open);
    box.addEventListener("input", () => { choose(null); open(); });
    box.addEventListener("keydown", key);
    box.addEventListener("blur", close);
    popup.addEventListener("mousedown", (e) => e.preventDefault());  // the box keeps the focus
    popup.addEventListener("click", (e) => { const cell = e.target.closest("[role=gridcell]"); if (cell) press(cell); });
  }

  async function send(address, body, signal) {
    const answer = await fetch(address, { headers: LIVE, cache: "no-store", signal, ...(body && { method: "POST", body: new URLSearchParams(body) }) });
    if (answer.status === 401 || answer.status === 409) {  // the session ended, or another account signed in
      document.dispatchEvent(new CustomEvent("tl:signed-out"));
    }
    const text = await answer.text();
    if (!answer.ok) throw new Error(answer.status);
    return JSON.parse(text);
  }
  const mine = () => form.dataset.account || "";

  const typed = () => folded(box.value);
  const shown = () => list.searches.filter((s) => folded(s).includes(typed()));
  // Whether there is something to offer, other than what is in the box already.
  const offers = () => shown().some((s) => folded(s) !== typed());

  function open() {
    if (!popup.hidden) return draw();
    if (ended || (list && typed() && !offers())) return;  // typed on after nothing fitted: that needs no question
    return asking ? asking.done : ask();
  }

  function ask() {
    const own = asking = new AbortController();
    say("");
    list = null;
    own.done = send(`/search/recent?account=${mine()}`, null, own.signal).then((now) => {
      if (asking !== own) return;  // shut meanwhile
      list = now;
      if (document.activeElement === box) draw();
    }).catch(() => {}).finally(() => { if (asking === own) asking = null; });
    return own.done;
  }

  function draw(what) {
    if (!offers()) {
      hide();
      if (what) say(`${what} ${list.kept ? "No recent searches." : "Your searches aren't kept."}`);
      return;
    }
    const searches = shown(), all = !typed();  // once something is typed only what fits it, as on a phone this covers the form
    note.textContent = all ? list.demo : "";
    note.hidden = !note.textContent;
    const rows = searches.map((s) => {
      const row = make("div", { role: "row" }), typedCell = make("div", { role: "gridcell", class: "typed", "data-does": "search" });
      typedCell.append(make("span", { dir: "auto" }, s));
      row.append(typedCell);
      if (all && !list.demo) row.append(make("div", { role: "gridcell", class: "act", "data-does": "remove", "aria-label": `Remove ${s}` }, "Remove"));
      row.typed = s;
      return row;
    });
    if (all && !list.demo) {
      const acts = make("div", { role: "row", class: "acts" });
      acts.append(make("div", { role: "gridcell", class: "act", "data-does": "clear" }, "Clear all"),
        make("div", { role: "gridcell", class: "act", "data-does": "stop" }, "Stop keeping my searches"));
      rows.push(acts);
    }
    grid.replaceChildren(...rows);
    grid.querySelectorAll("[role=gridcell]").forEach((cell, n) => { cell.id = `recent-${n}`; cell.setAttribute("aria-selected", "false"); });
    const was = popup.hidden;
    popup.hidden = false;
    box.setAttribute("aria-expanded", "true");
    fit();
    choose(at);
    const count = note.textContent || `${searches.length} recent search${searches.length === 1 ? "" : "es"}`;
    if (was || what || said.dataset.count !== count) say(`${what || ""} ${count}`.trim());
    said.dataset.count = count;
  }

  const say = (words) => { said.textContent = words; };

  function hide() {
    if (popup.hidden) return;
    popup.hidden = true;
    grid.replaceChildren();
    choose(null);
    box.setAttribute("aria-expanded", "false");
    say("");
  }

  // Also a list that is still on its way.
  function close() {
    if (!popup) return;
    hide();
    asking?.abort();
    asking = list = null;
  }

  // Above a phone's keyboard, which covers the page without making it smaller.
  function fit() {
    if (!popup || popup.hidden) return;
    const screen = window.visualViewport, left = screen.offsetTop + screen.height - box.getBoundingClientRect().bottom - 10;
    popup.style.maxHeight = `${Math.max(134, Math.min(left, 510))}px`;  // three rows at least
  }

  const cells = (row) => [...row.querySelectorAll("[role=gridcell]")];

  function choose(cell) {
    grid.querySelector("[aria-selected=true]")?.setAttribute("aria-selected", "false");
    const row = cell && grid.children[Math.min(cell[0], grid.children.length - 1)];
    if (!row) {
      at = null;
      box.removeAttribute("aria-activedescendant");
      return;
    }
    const across = cells(row), column = Math.min(cell[1], across.length - 1), chosen = across[column];
    at = [[...grid.children].indexOf(row), column];
    chosen.setAttribute("aria-selected", "true");
    box.setAttribute("aria-activedescendant", chosen.id);
    chosen.scrollIntoView({ block: "nearest" });
  }

  async function key(e) {
    if (e.isComposing || e.ctrlKey || e.metaKey) return;
    const shut = popup.hidden;
    if (e.key === "Escape" && (!shut || asking)) {
      e.preventDefault();  // which would empty the box as well
      return close();
    }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (shut) await open();
      if (popup.hidden) return;
      const last = grid.children.length - 1, down = e.key === "ArrowDown";
      if (!at) choose([down ? 0 : last, 0]);
      else if (at[0] === (down ? last : 0)) choose(null);  // back in the box
      else choose([at[0] + (down ? 1 : -1), at[1]]);
    } else if (shut) {
      return;
    } else if (at && e.key === "ArrowRight") {
      e.preventDefault();
      choose([at[0], at[1] + 1]);
    } else if (at && e.key === "ArrowLeft" && at[1]) {
      e.preventDefault();
      choose([at[0], at[1] - 1]);
    } else if (at && e.key === "Enter") {
      e.preventDefault();
      press(document.getElementById(box.getAttribute("aria-activedescendant")));
    } else if (at && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
      choose(null);  // in the box again
    }
  }

  function press(cell) {
    const search = cell.parentElement.typed;
    const does = {
      search: () => { box.value = search; form.requestSubmit(); },
      remove: () => change("remove", { q: search }, "Removed."),
      clear: () => change("clear", {}, "Cleared."),
      stop: () => change("keep", {}, "Stopped."),
    };
    does[cell.dataset.does]();
  }

  async function change(what, body, done) {
    try {
      const now = await send(`/search/recent/${what}`, { ...body, account: mine() });
      if (ended || popup.hidden) return;
      list = now;
      const again = document.getElementById("keep-again");  // for an account that can't open Settings
      if (again && !list.kept) again.hidden = false;
      const left = shown().length;  // never from a Remove on to what is under the list
      at = at && left ? [Math.min(at[0], left - 1), at[1]] : null;
      draw(done);
    } catch {
      if (ended || popup.hidden) return;
      note.textContent = "That wasn't saved. Try again.";
      note.hidden = false;
      say(note.textContent);
    }
  }

  document.addEventListener("tl:signed-out", () => { ended = true; close(); });
  addEventListener("pagehide", close);  // the browser can keep the page for Back
  document.addEventListener("tl:searchbox", begin);
  window.visualViewport?.addEventListener("resize", fit);
  begin();
})();
