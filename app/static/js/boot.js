/* Flash-free early theme and embedded-mode bootstrap (CSP script-src 'self' safe) */
(function () {
  try {
    var p = new URLSearchParams(window.location.search);
    var t = p.get("theme");
    var emb = p.get("embedded");
    var isEmbedded = emb === "1" || emb === "true";
    var isEmbedRoute = window.location.pathname.indexOf("/embed/") === 0;

    if (isEmbedded) {
      document.documentElement.classList.add("embedded-dashboard");
    }

    if (t === "light" || t === "dark") {
      document.documentElement.setAttribute("data-theme", t);
    } else if (isEmbedded) {
      document.documentElement.setAttribute("data-theme", "light");
    } else if (isEmbedRoute) {
      if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
        document.documentElement.setAttribute("data-theme", "light");
      }
    } else {
      var saved = null;
      try {
        saved = window.localStorage.getItem("xmr_eta_theme");
      } catch (_) {}
      if (saved === "light" || saved === "dark") {
        document.documentElement.setAttribute("data-theme", saved);
      } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
        document.documentElement.setAttribute("data-theme", "light");
      }
    }
  } catch (_) {}
})();
