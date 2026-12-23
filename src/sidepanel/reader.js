// Only the extension view loads this file. The source document owns all
// storage, selections, requests and pending AI work, even after the view closes.
const marginReader = (() => {
  const params = new URLSearchParams(location.search);
  const tabId = Number(params.get("tab"));
  const documentId = params.get("doc");
  const port = chrome.tabs.connect(tabId, { documentId, name: "margin-reader" });
  let revision;
  function send(type, data = {}) {
    port.postMessage({ type, revision, ...data });
  }
  function close() {
    document.body.replaceChildren();
    window.close();
  }
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    close();
  });

  // Markdown and IDs originate in site storage. Never grant raw article
  // markup, remote embeds or site-supplied controls extension privileges.
  function markdown(text) {
    const template = document.createElement("template");
    template.innerHTML = marked.parse(text);
    const allowed = new Set("P BR HR STRONG EM B I DEL S U SUB SUP BLOCKQUOTE CODE PRE H1 H2 H3 H4 H5 H6 UL OL LI TABLE THEAD TBODY TR TD TH A".split(" "));
    for (const node of template.content.querySelectorAll("*")) {
      if (!allowed.has(node.tagName)) {
        node.replaceWith(node.textContent);
        continue;
      }
      const href = node.getAttribute("href");
      for (const attr of [...node.attributes]) node.removeAttribute(attr.name);
      if (node.tagName === "A" && /^https?:\/\//i.test(href)) {
        node.href = href;
        node.target = "_blank";
        node.rel = "noopener noreferrer";
      }
    }
    return template.innerHTML;
  }

  function start(receive, visible) {
    port.onMessage.addListener(message => {
      if (message.type === "close") return close();
      revision = message.revision;
      receive(message);
    });
    const body = document.getElementById("kb-cp-body");
    let frame;
    function report() {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        send("visible", { ids: [...body.querySelectorAll(".kb-cmt-card")]
          .map(card => card.id.slice(7)).filter(visible) });
      });
    }
    body.addEventListener("scroll", report, { passive: true });
    new ResizeObserver(report).observe(body);
    new MutationObserver(report).observe(body, { childList: true, subtree: true });
    send("ready");
  }
  return { start, send, markdown, comments: [] };
})();
