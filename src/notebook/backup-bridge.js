// The ordinary localhost notebook cannot use the extension API. A deliberate click
// can open the extension's restore page. The bridge never transfers a file or token.
if (window === window.top && location.port === "8765" && /^\/notebook\/?$/.test(location.pathname)) {
  document.documentElement.dataset.marginBackupAvailable = "true";
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target.closest("[data-margin-open-restore]")) {
      chrome.runtime.sendMessage({ type: "OPEN_NOTEBOOK_RESTORE" }).catch(() => {});
    }
  });
}
