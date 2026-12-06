/* Theme init + toggle. Loaded synchronously in <head> (before the body
 * paints) so the saved theme is applied with no flash of the wrong one.
 * The DEFAULT is the app's dark theme (no attribute set); light theme is
 * opt-in and sets data-theme="light" on <html>. Choice persists in
 * localStorage, which works both in a real browser and in the pywebview
 * desktop window (per-profile). CSP-safe: this is an external 'self'
 * script, not inline. Shared by index.html and doc.html so the docs
 * window honors the same preference.
 */
(function () {
  try {
    var saved = localStorage.getItem("ma-theme");
    if (saved === "light") {
      document.documentElement.setAttribute("data-theme", "light");
    }
    // Any other value (incl. "dark", null) leaves the default dark theme.
  } catch (e) {
    /* private mode / storage blocked -- just use the default theme */
  }

  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function apply(theme) {
    if (theme === "light") document.documentElement.setAttribute("data-theme", "light");
    else document.documentElement.removeAttribute("data-theme");
    try { localStorage.setItem("ma-theme", theme); } catch (e) {}
    var btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.setAttribute(
        "aria-label", theme === "light" ? "Switch to dark theme" : "Switch to light theme");
      btn.setAttribute("title", theme === "light" ? "Switch to dark theme" : "Switch to light theme");
    }
  }

  function wire() {
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    apply(currentTheme()); // sync the button's label to the active theme
    btn.addEventListener("click", function () {
      apply(currentTheme() === "light" ? "dark" : "light");
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
