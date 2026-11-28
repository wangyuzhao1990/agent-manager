/* Applies the saved colour theme before first paint (CSP: external script). */
(() => {
  "use strict";

  const KEY = "tm.theme";
  let saved = "";
  try {
    saved = localStorage.getItem(KEY) || "";
  } catch {
    saved = "";
  }

  let theme = saved === "light" || saved === "dark" ? saved : "";
  if (!theme) {
    const prefersLight =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    theme = prefersLight ? "light" : "dark";
  }
  document.documentElement.dataset.theme = theme;

  window.__tmTheme = {
    key: KEY,
    current: () => document.documentElement.dataset.theme || "dark",
    set(value, persist = true) {
      const next = value === "light" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      if (persist) {
        try {
          localStorage.setItem(KEY, next);
        } catch {
          /* storage may be unavailable in private mode */
        }
      }
      return next;
    },
  };
})();
