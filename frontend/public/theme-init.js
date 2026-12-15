// Applies the saved theme before the app loads, so there is no flash of the wrong theme.
// Dark is the default. Keep the storage key in sync with src/lib/theme.ts.
(function () {
  try {
    var saved = window.localStorage.getItem("openspan03-theme");
    document.documentElement.dataset.theme = saved === "light" ? "light" : "dark";
  } catch (e) {
    document.documentElement.dataset.theme = "dark";
  }
})();
