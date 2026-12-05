"use strict";
// Synchronous head script: restore the local theme before loading the stylesheet.
// Keep this external so the server can retain script-src 'self' without unsafe-inline.
try {
  document.documentElement.dataset.theme = localStorage.getItem("hardware-studio-theme") === "dark" ? "dark" : "light";
} catch {
  document.documentElement.dataset.theme = "light";
}
