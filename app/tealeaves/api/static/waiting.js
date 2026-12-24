/* The waiting page (#6): every 10 seconds, ask whether an admin has let this account in, and open tealeaves when
   one has. A 401 means the session ended (the account was turned away, or signed out elsewhere): reload, so the
   sign-in page says why. */
(() => {
  const tick = async () => {
    if (document.visibilityState === "visible") {
      try {
        const r = await fetch("/waiting/status", { credentials: "same-origin", cache: "no-store",
                                                   headers: { "X-Tealeaves-Live": "1" } });
        if (r.status === 401) { location.reload(); return; }
        if (r.ok && (await r.json()).access === "admin") { location.assign("/"); return; }
      } catch { /* the server is restarting; try again */ }
    }
    setTimeout(tick, 10000);
  };
  setTimeout(tick, 10000);
})();
