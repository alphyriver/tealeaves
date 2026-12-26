/* The people selected on People (#227). The selection is kept for this tab (ids only, never names) while you page,
   search, filter and sort, so two copies of one person can be found by different searches and then merged. The bar
   counts everyone selected, and says how many of them aren't on this page. An action that worked clears it. */
(() => {
  const bar = document.getElementById("pickbar");
  const KEY = "people-selected", SENT = "people-sent", MOST = 500;
  const boxes = () => [...document.querySelectorAll('input[type=checkbox][form="pickbar"]')];
  let picked = new Set();

  const read = (key) => { try { return JSON.parse(sessionStorage.getItem(key)) || []; } catch { return []; } };
  const write = (key, ids) => { try { sessionStorage.setItem(key, JSON.stringify(ids)); } catch { /* this page only */ } };

  function draw() {
    if (!bar) return;
    const here = new Set(boxes().map((b) => b.value));
    const away = [...picked].filter((id) => !here.has(id));
    boxes().forEach((b) => { b.checked = picked.has(b.value); });
    const n = picked.size;
    const words = (n ? `${n} selected` : "") + (n >= MOST ? ", the most at once" : "")
      + (away.length ? `, ${away.length} not on this page` : "");
    const count = bar.querySelector("[data-count]");
    if (count.textContent !== words) count.textContent = words;
    bar.classList.toggle("on", n > 0);
    bar.querySelector("[data-merge]").disabled = n < 2;
    // Those on other pages go along as hidden fields.
    bar.querySelectorAll("input[data-away]").forEach((el) => el.remove());
    bar.append(...away.map((id) => {
      const el = document.createElement("input");
      Object.assign(el, { type: "hidden", name: "id", value: id });
      el.dataset.away = "";
      return el;
    }));
  }

  // What the page starts with: the selection, less whoever the action just done was sent for.
  function start() {
    const sent = document.querySelector("#done[data-acted]") ? read(SENT) : [];
    picked = new Set(read(KEY).filter((id) => !sent.includes(id)));
    write(KEY, [...picked]);
    write(SENT, []);
    draw();
  }

  document.addEventListener("change", (e) => {
    if (!e.target.matches('input[form="pickbar"]')) return;
    if (e.target.checked && picked.size >= MOST) e.target.checked = false;
    else if (e.target.checked) picked.add(e.target.value);
    else picked.delete(e.target.value);
    write(KEY, [...picked]);
    draw();
  });
  // Enter on a checkbox would send the form with its first button; only pressing a button does.
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches('input[form="pickbar"]')) e.preventDefault();
  });
  bar?.addEventListener("submit", () => write(SENT, [...picked]));
  bar?.querySelector("[data-clear]").addEventListener("click", () => {
    picked.clear();
    write(KEY, []);
    draw();
    bar.focus({ preventScroll: true }); // Clear itself is gone now
  });
  // Back brings a page out of the browser's memory with the selection it had then.
  window.addEventListener("pageshow", (e) => { if (e.persisted) start(); });
  start();
})();
