/* Essential cookies support sign-in. This file creates no tracking cookies. */
(function () {
  "use strict";
  var VERSION = 1;
  var KEY = "glyph:cookie-preferences:v1";
  var banner, announcement, acceptButton, opener = null;
  var preferences = null;

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function readPreference() {
    try {
      var saved = JSON.parse(localStorage.getItem(KEY) || "null");
      if (saved && saved.version === VERSION && typeof saved.optionalAllowed === "boolean") return saved;
    } catch (_) { /* The banner also works when browser storage is unavailable. */ }
    return null;
  }
  function visible(node) {
    if (!node || !node.isConnected || typeof node.focus !== "function") return false;
    var rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0 && rect.left < window.innerWidth && rect.top < window.innerHeight;
  }
  function dismiss() {
    banner.hidden = true;
    if (opener) {
      var target = visible(opener) ? opener : document.getElementById("menuBtn");
      if (visible(target)) target.focus();
    }
    opener = null;
  }
  function choose(optionalAllowed) {
    preferences = {version: VERSION, optionalAllowed: optionalAllowed, updated: new Date().toISOString()};
    var stored = true;
    try { localStorage.setItem(KEY, JSON.stringify(preferences)); }
    catch (_) { stored = false; }
    dismiss();
    announcement.textContent = (optionalAllowed
      ? "Optional cookies accepted. Glyph currently uses no optional tracking cookies."
      : "Optional cookies rejected. Essential sign-in cookies remain enabled.") +
      (stored ? "" : " Your browser could not save this choice, so it applies for this visit.");
  }
  function createBanner() {
    if (banner) return;
    banner = element("aside");
    banner.id = "glyph-cookie-banner";
    banner.hidden = true;
    banner.setAttribute("role", "region");
    banner.setAttribute("aria-labelledby", "glyph-cookie-title");
    banner.setAttribute("aria-describedby", "glyph-cookie-description");
    var header = element("div", "glyph-cookie-head");
    var title = element("h2", "glyph-cookie-title", "Your cookie preferences");
    title.id = "glyph-cookie-title";
    var close = element("button", "glyph-cookie-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "Close cookie preferences");
    close.addEventListener("click", dismiss);
    header.append(title, close);
    var description = element("p", "glyph-cookie-description", "Essential cookies keep you signed in. Accept or reject optional cookies; Glyph currently uses no optional tracking cookies.");
    description.id = "glyph-cookie-description";
    var actions = element("div", "glyph-cookie-actions");
    acceptButton = element("button", "glyph-cookie-action", "Accept");
    acceptButton.type = "button";
    acceptButton.setAttribute("aria-label", "Accept optional cookies");
    acceptButton.addEventListener("click", function () { choose(true); });
    var rejectButton = element("button", "glyph-cookie-action", "Reject");
    rejectButton.type = "button";
    rejectButton.setAttribute("aria-label", "Reject optional cookies");
    rejectButton.addEventListener("click", function () { choose(false); });
    actions.append(acceptButton, rejectButton);
    var legal = element("p", "glyph-cookie-legal");
    var link = element("a", "", "Privacy & terms");
    link.href = "/legal#cookies";
    legal.append(link, document.createTextNode(" · Change your choice anytime in Cookie preferences."));
    banner.append(header, description, actions, legal);
    banner.addEventListener("keydown", function (event) {
      // A choice never traps focus or triggers Glyph's underlying editor shortcuts.
      event.stopPropagation();
      if (event.key === "Escape") { event.preventDefault(); dismiss(); }
    });
    announcement = element("p", "glyph-cookie-screenreader");
    announcement.setAttribute("role", "status");
    announcement.setAttribute("aria-live", "polite");
    document.body.append(banner, announcement);
  }
  function openPreferences(userInitiated) {
    createBanner();
    if (userInitiated) opener = document.activeElement;
    banner.hidden = false;
    announcement.textContent = "";
    if (userInitiated) acceptButton.focus();
  }
  window.openGlyphCookiePreferences = function () { openPreferences(true); };
  function initialize() {
    preferences = readPreference();
    createBanner();
    if (!preferences) openPreferences(false);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initialize, {once: true});
  else initialize();
})();
