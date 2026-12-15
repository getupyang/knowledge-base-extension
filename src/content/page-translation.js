// Translate readable blocks in place without replacing the page's text nodes.
const marginPageTranslation = (() => {
  const supportedPage = window === window.top && /^https?:$/.test(location.protocol);
  const blockSelector = 'h1,h2,h3,h4,h5,h6,p,[data-as="p"],li,td,th';
  const isX = /(^|\.)(x|twitter)\.com$/i.test(location.hostname);
  const xReaderSelector = '[data-testid="twitterArticleReadView"]';
  const xRichTextSelector = ':is([data-testid="twitterArticleRichTextView"],[data-testid="longformRichTextComponent"])';
  const xTitleSelector = '[data-testid="twitterArticleTitle"],[data-testid="twitter-article-title"]';
  const xBodySelector = `${xRichTextSelector} :is(${blockSelector},[data-block="true"],.public-DraftStyleDefault-block)`;
  const skipSelector = [
    "nav", "aside", "footer", "form", "button", "input", "textarea", "select", "svg",
    "pre", "script", "style", "[hidden]", '[aria-hidden="true"]', '[contenteditable]:not([contenteditable="false" i])',
    '[role="navigation"]', '[role="complementary"]', '[role="menu"]', '[role="button"]',
    '[translate="no"]', "#table-of-contents", "#sidebar",
    "#kb-comment-panel", "#kb-page-tools", "#kb-toast", "[data-margin-translation]",
  ].join(",");
  const english = /\p{Script=Latin}/u;
  const han = /\p{Script=Han}/u;
  const options = { sourceLanguage: "en", targetLanguage: "zh" };
  const preferenceKey = "margin_page_translation_engine";
  const inserted = new Set();
  const placeholders = new Map();
  const cache = new Map();
  let current;
  let dock;
  let button;
  let methodButton;
  let status;
  let picker;
  let remember;
  let preferred;
  let downloadToast;

  function pageKey() {
    return location.origin + location.pathname + location.search;
  }

  function reset() {
    current?.controller.abort();
    current?.observer.disconnect();
    if (current) stopDiscovery(current);
    current?.translator?.destroy();
    current = undefined;
    for (const node of inserted) node.remove();
    inserted.clear();
    for (const node of placeholders.values()) node.remove();
    placeholders.clear();
    dismissDownload();
    if (!button) return;
    button.textContent = "翻译";
    button.setAttribute("aria-pressed", "false");
    status.textContent = "";
    status.hidden = true;
  }

  function setStatus(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  function showDownload(text) {
    if (!downloadToast?.isConnected) downloadToast = showToast(text, "info", { duration: 0 });
    else downloadToast.textContent = text;
  }

  function dismissDownload() {
    downloadToast?.remove();
    downloadToast = undefined;
  }

  function blocks() {
    const main = document.querySelector('main,[role="main"]');
    const reader = isX && document.querySelector(xReaderSelector);
    const root = reader || main?.querySelector("#content-area") || main ||
      document.querySelector("article") || document.body;
    const selector = isX
      ? [xTitleSelector, xBodySelector, ...(reader ? [] : ['[data-testid="tweetText"]'])].join(",")
      : blockSelector;
    return [...root.querySelectorAll(selector)].flatMap(element => {
      if (element.closest(skipSelector) || !element.checkVisibility({ visibilityProperty: true })) return [];
      // On X the document language describes the interface. A post may declare its own language.
      const languageNode = element.closest("[lang]");
      const language = (!isX || root.contains(languageNode)) ? languageNode?.lang : undefined;
      if (language && !/^en(?:-|$)/i.test(language)) return [];
      // Nested paragraphs are handled on their own. Keep a list item's lead above its sublist.
      if (isX && element.querySelector(selector)) return [];
      const boundary = isX ? undefined
        : [...element.children].find(child => child.matches(blockSelector + ",ul,ol,table,div"));
      const parts = [];
      function collect(node) {
        if (node.nodeType === Node.TEXT_NODE) {
          parts.push(node.data);
        } else if (node.nodeType === Node.ELEMENT_NODE && !node.matches(skipSelector)) {
          if (node.matches("code,kbd,samp")) parts.push({ literal: node.textContent });
          else if (node.matches("br")) parts.push(" ");
          else for (const child of node.childNodes) collect(child);
        }
      }
      for (const node of element.childNodes) {
        if (node === boundary) break;
        collect(node);
      }
      const prose = parts.filter(part => typeof part === "string").join(" ");
      if (!english.test(prose) || han.test(prose)) return [];
      return [{ element, boundary, parts, source: sourceText(parts) }];
    });
  }

  async function translateBlock(parts, translator, signal) {
    const literals = [];
    const source = parts.map(part => typeof part === "string" ? part : `⟦${literals.push(part.literal) - 1}⟧`)
      .join("").replace(/\s+/g, " ").trim();
    const result = (await translator.translate(source, { signal })).trim();
    const markers = [...result.matchAll(/⟦\s*(\d+)\s*⟧/g)].map(match => Number(match[1]));
    let translation = result;
    if (literals.length && (markers.length !== literals.length ||
        new Set(markers).size !== literals.length || markers.some(index => index >= literals.length))) {
      // If the model changes a placeholder, keep the literal and translate each surrounding text run.
      const runs = [""];
      for (const part of parts) {
        if (typeof part === "string") runs[runs.length - 1] += part;
        else runs.push("");
      }
      translation = "";
      for (const [index, run] of runs.entries()) {
        signal.throwIfAborted();
        if (english.test(run)) {
          const translatedRun = (await translator.translate(run.trim(), { signal })).trim();
          translation += run.replace(run.trim(), () => translatedRun);
        } else {
          translation += run;
        }
        translation += literals[index] ?? "";
      }
    } else if (literals.length) {
      translation = result.replace(/⟦\s*(\d+)\s*⟧/g, (_, index) => literals[Number(index)]);
    }
    signal.throwIfAborted();
    if (!translation.trim()) throw new Error("Empty translation");
    return translation;
  }

  function createHost({ element, boundary }) {
    if (!element.isConnected || (boundary && boundary.parentNode !== element)) return null;
    const host = document.createElement("span");
    host.setAttribute("data-margin-translation", "");
    host.lang = "zh-Hans";
    host.setAttribute("translate", "no");
    element.insertBefore(host, boundary || null);
    return host;
  }

  function showPlaceholder(block) {
    if (placeholders.has(block)) return;
    const host = createHost(block);
    if (!host) return;
    host.setAttribute("data-margin-translation-pending", "");
    host.setAttribute("aria-hidden", "true");
    placeholders.set(block, host);
  }

  function removePlaceholder(block) {
    placeholders.get(block)?.remove();
    placeholders.delete(block);
  }

  function insert(block, text) {
    const host = placeholders.get(block) || createHost(block);
    placeholders.delete(block);
    if (!host?.isConnected) return;
    host.removeAttribute("data-margin-translation-pending");
    host.removeAttribute("aria-hidden");
    // Keep translated text out of Margin's original-text walkers and page captures.
    const line = document.createElement("span");
    line.textContent = text;
    host.attachShadow({ mode: "closed" }).appendChild(line);
    inserted.add(host);
  }

  function active(job) {
    return current === job && pageKey() === job.key && !job.controller.signal.aborted;
  }

  function inViewport(element) {
    const rect = element.getBoundingClientRect();
    return element.isConnected && rect.bottom > 0 && rect.top < innerHeight;
  }

  function sourceText(parts) {
    return parts.map(part => typeof part === "string" ? part : "`" + part.literal + "`")
      .join("").replace(/\s+/g, " ").trim();
  }

  function keyFor(job, block) {
    return job.engine + JSON.stringify(block.parts);
  }

  function complete(job, block, text) {
    job.awaiting.delete(block.element);
    job.visible.delete(block);
    job.observer.unobserve(block.element);
    if (text) {
      cache.set(keyFor(job, block), text);
      insert(block, text);
      button.textContent = "隐藏译文";
    } else {
      job.failures++;
      removePlaceholder(block);
    }
  }

  function pause(job, message) {
    if (!active(job)) return;
    job.failed = true;
    job.controller.abort();
    job.observer.disconnect();
    stopDiscovery(job);
    job.translator?.destroy();
    job.translator = null;
    for (const block of job.awaiting.values()) removePlaceholder(block);
    button.textContent = "重试翻译";
    setStatus(message);
    showToast(message, "error");
  }

  function translateWithGPT(job, batch) {
    const { signal } = job.controller;
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      const port = chrome.runtime.connect({ name: "MARGIN_PAGE_TRANSLATION" });
      const received = new Set();
      let finished = false;
      const finish = error => {
        if (finished) return;
        finished = true;
        signal.removeEventListener("abort", abort);
        port.disconnect();
        if (error) reject(error);
        else resolve(received);
      };
      const abort = () => finish(signal.reason);
      signal.addEventListener("abort", abort, { once: true });
      port.onDisconnect.addListener(() => {
        if (!finished) finish(new Error("GPT 翻译连接中断，请重试。"));
      });
      port.onMessage.addListener(message => {
        if (!active(job)) return;
        if (message.error || message.done) {
          finish(message.error ? new Error(message.error) : null);
          return;
        }
        const block = Number.isInteger(message.index) && batch[message.index];
        if (!block || received.has(block) || typeof message.text !== "string") return;
        received.add(block);
        const literals = block.parts.filter(part => typeof part !== "string");
        let text = message.text.trim();
        for (const { literal } of literals) {
          if (!text.includes(literal)) { text = ""; break; }
          text = text.replaceAll("`" + literal + "`", () => literal);
        }
        complete(job, block, text);
      });
      port.postMessage({ blocks: batch.map(block => block.source) });
    });
  }

  async function loadVisible(job) {
    if (!active(job) || job.discovery || !job.ready || job.running || document.visibilityState === "hidden") return;
    const batch = [];
    let length = 0;
    for (const block of job.visible) {
      if (!job.awaiting.has(block.element) || !inViewport(block.element)) continue;
      const cached = cache.get(keyFor(job, block));
      if (cached) {
        complete(job, block, cached);
        continue;
      }
      if (job.engine === "gpt" && block.source.length > 12000) {
        complete(job, block, "");
        continue;
      }
      if (batch.length && length + block.source.length > 4500) break;
      batch.push(block);
      length += block.source.length;
      if (batch.length === (job.engine === "gpt" ? 8 : 1)) break;
    }
    if (!batch.length) {
      setStatus(job.failures ? `${job.failures} 处正文未能翻译。` : "");
      if (!job.awaiting.size && !inserted.size) pause(job, "翻译失败，请重试。");
      return;
    }
    job.running = true;
    job.inFlight = new Set(batch);
    batch.forEach(showPlaceholder);
    setStatus(job.engine === "gpt" ? "正在用 GPT 订阅翻译…" : "正在本地翻译…");
    try {
      if (job.engine === "gpt") {
        const received = await translateWithGPT(job, batch);
        if (!active(job)) return;
        for (const block of batch) {
          if (!received.has(block)) complete(job, block, "");
        }
      } else {
        const [block] = batch;
        let text;
        try {
          text = await translateBlock(block.parts, job.translator, job.controller.signal);
        } catch { /* A failed local paragraph does not interrupt the queue. */ }
        if (active(job)) complete(job, block, text);
      }
    } catch (error) {
      if (active(job)) pause(job, error.message || "翻译失败，请重试。");
    } finally {
      job.running = false;
      job.inFlight.clear();
      if (active(job)) queueMicrotask(() => loadVisible(job));
    }
  }

  async function prepareLocal(job) {
    let preparationTimer;
    const toastTimer = setTimeout(() => {
      if (active(job) && !downloadToast?.isConnected) {
        showDownload("正在准备本地翻译。首次使用需要下载模型。");
      }
    }, 450);
    const waitForModel = () => {
      clearTimeout(preparationTimer);
      preparationTimer = setTimeout(() => {
        if (!active(job)) return;
        dismissDownload();
        pause(job, "Chrome 翻译模型准备超时，请联网后重试。");
      }, 60000);
    };
    try {
      waitForModel();
      // Keep create() in the real click to allow Chrome's first language-pack download.
      const translator = await Translator.create({
        ...options,
        signal: job.controller.signal,
        monitor(monitor) {
          monitor.addEventListener("downloadprogress", event => {
            if (!active(job) || job.ready) return;
            waitForModel();
            if (event.loaded < 1) {
              const message = `首次使用，正在下载本地翻译模型 ${Math.round(event.loaded * 100)}%`;
              setStatus(message);
              showDownload(message);
            }
          });
        },
      });
      if (!active(job)) {
        translator.destroy();
        return;
      }
      job.translator = translator;
      job.ready = true;
      loadVisible(job);
    } catch (error) {
      if (active(job)) pause(job, error.name === "NotSupportedError"
        ? "当前 Chrome 无法启用英译中。"
        : "本地翻译启动失败，请检查网络后重试。");
    } finally {
      clearTimeout(preparationTimer);
      clearTimeout(toastTimer);
      if (current === job) dismissDownload();
    }
  }

  function stopDiscovery(job) {
    job.discovery?.disconnect();
    clearTimeout(job.discoveryTimeout);
    job.discovery = undefined;
  }

  function observeBlocks(job, pending) {
    for (const block of pending) {
      job.awaiting.set(block.element, block);
      job.observer.observe(block.element);
    }
  }

  function waitForXContent(job) {
    job.discovery = new MutationObserver(() => {
      if (!active(job)) return;
      const pending = blocks();
      if (!pending.length) return;
      stopDiscovery(job);
      observeBlocks(job, pending);
    });
    job.discovery.observe(document.body, {
      childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ["data-testid", "lang", "hidden", "aria-hidden"],
    });
    job.discoveryTimeout = setTimeout(() => {
      if (!active(job)) return;
      reset();
      setStatus("此页没有找到可翻译的英文正文。");
    }, 8000);
  }

  function start(engine) {
    reset();
    setPicker(false);
    if (engine === "free" && typeof Translator === "undefined") {
      setStatus("当前浏览器无法使用本地翻译，请在新版桌面 Chrome 中打开此页。");
      return;
    }
    const pending = blocks();
    if (!pending.length && !isX) {
      setStatus("此页没有找到可翻译的英文正文。");
      return;
    }
    const job = {
      key: pageKey(), engine, controller: new AbortController(), failures: 0,
      awaiting: new Map(),
      visible: new Set(), inFlight: new Set(), ready: engine === "gpt",
    };
    job.observer = new IntersectionObserver(entries => {
      if (!active(job)) return;
      for (const entry of entries) {
        const block = job.awaiting.get(entry.target);
        if (!block) continue;
        if (entry.isIntersecting) {
          job.visible.add(block);
          if (!job.ready) showPlaceholder(block);
        } else {
          job.visible.delete(block);
          if (!job.inFlight.has(block)) removePlaceholder(block);
        }
      }
      loadVisible(job);
    });
    current = job;
    button.textContent = "取消翻译";
    button.setAttribute("aria-pressed", "true");
    setStatus(!pending.length || engine === "gpt" ? "正在识别当前可见正文…" : "正在准备本地翻译…");
    if (pending.length) observeBlocks(job, pending);
    else waitForXContent(job);
    if (!job.ready) prepareLocal(job);
  }

  function showPicker() {
    remember.checked = Boolean(preferred);
    setPicker(true);
    picker.querySelector("button").focus({ preventScroll: true });
  }

  function setPicker(open) {
    picker.hidden = !open;
    dock.toggleAttribute("data-picker-open", open);
    methodButton.setAttribute("aria-expanded", String(open));
  }

  function toggle(event) {
    if (!event.isTrusted) return;
    if (current?.failed) start(current.engine);
    else if (current) reset();
    else if (preferred) start(preferred);
    else if (picker.hidden) showPicker();
    else setPicker(false);
  }

  return {
    supportedPage,
    bind(container) {
      dock = container;
      button = dock.querySelector("#kb-dock-translate");
      methodButton = dock.querySelector("#kb-dock-translation-method");
      status = dock.querySelector("#kb-translation-status");
      picker = dock.querySelector("#kb-translation-picker");
      remember = dock.querySelector("#kb-translation-remember");
      button.addEventListener("click", toggle);
      methodButton.addEventListener("click", event => {
        if (!event.isTrusted) return;
        if (picker.hidden) showPicker();
        else setPicker(false);
      });
      document.addEventListener("pointerdown", event => {
        if (!picker.hidden && !dock.contains(event.target)) setPicker(false);
      });
      dock.addEventListener("keydown", event => {
        if (event.key !== "Escape" || picker.hidden) return;
        setPicker(false);
        button.focus({ preventScroll: true });
      });
      for (const choice of picker.querySelectorAll("[data-translation-engine]")) {
        choice.addEventListener("click", event => {
          if (!event.isTrusted) return;
          const engine = choice.dataset.translationEngine;
          preferred = remember.checked ? engine : undefined;
          if (preferred) chrome.storage.local.set({ [preferenceKey]: preferred }).catch(() => {});
          else chrome.storage.local.remove(preferenceKey).catch(() => {});
          button.focus({ preventScroll: true });
          start(engine);
        });
      }
      const setPreference = value => {
        preferred = value === "gpt" || value === "free" ? value : undefined;
      };
      let changed = false;
      chrome.storage.onChanged?.addListener((changes, area) => {
        if (area !== "local" || !changes[preferenceKey]) return;
        changed = true;
        setPreference(changes[preferenceKey].newValue);
      });
      chrome.storage.local.get(preferenceKey).then(stored => {
        if (!changed) setPreference(stored[preferenceKey]);
      }).catch(() => {});
      document.addEventListener("visibilitychange", () => {
        if (current) loadVisible(current);
      });
    },
    onNavigation() {
      if (current && pageKey() === current.key) return;
      reset();
      if (picker) setPicker(false);
      cache.clear();
    },
  };
})();
