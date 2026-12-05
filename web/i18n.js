"use strict";

(() => {
  const preference = "hardware-studio-ui-language";
  const columns = new Map([["ko", -1], ["en", 0], ["zh-CN", 1]]);
  const messages = window.studioMessages;
  let language = "ko";
  try {
    const saved = localStorage.getItem(preference);
    if (columns.has(saved)) language = saved;
  } catch { /* The selection still works for this session. */ }
  document.documentElement.lang = language;

  const variable = /\{(\d+)\}/g;
  const escape = part => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const patterns = [];
  for (const [source, translations] of Object.entries(messages)) {
    const parts = source.split(variable);
    if (parts.length === 1 || /\{\d+\}\s*\{\d+\}/.test(source)) continue;
    const slots = [];
    const pattern = parts.map((part, i) => {
      if (i % 2 === 0) return escape(part);
      slots.push(part);
      return /^\s*(개|회|초|자|줄|토큰|바이트|단계|차 시도|%)/.test(parts[i + 1]) ? "([\\d.,]+)" : "([^·\\n]*?)";
    }).join("");
    patterns.push({ match: new RegExp("^" + pattern + "$"), slots, translations,
      specificity: source.replace(variable, "").length });
  }
  patterns.sort((a, b) => b.specificity - a.specificity);

  function translate(value, depth = 0) {
    if (language === "ko" || !/[가-힣]/.test(value) || depth > 4) return value;
    const key = value.trim();
    const column = columns.get(language);
    let result = Object.hasOwn(messages, key) ? messages[key][column] : undefined;
    if (result === undefined && key.length <= 1024) {
      for (const { match, slots, translations } of patterns) {
        const captures = match.exec(key);
        if (!captures) continue;
        result = translations[column].replace(variable, (_, slot) => captures[slots.indexOf(slot) + 1]);
        break;
      }
    }
    if (result === undefined) {
      const segments = key.split(/(\s+·\s+|\n)/);
      if (segments.length === 1) return value;
      result = segments.map((segment, i) => i % 2 ? segment : translate(segment, depth + 1)).join("");
    }
    return value.slice(0, value.indexOf(key)) + result + value.slice(value.indexOf(key) + key.length);
  }

  // Keep source text on its DOM node so open dialogs can switch language in place.
  const originals = new WeakMap();
  const attributes = ["title", "aria-label", "aria-description", "placeholder", "data-placeholder", "alt", "label"];
  const excluded = '[translate="no"],script,style,svg,[contenteditable="true"],#syntax-layer,#line-numbers,#change-lines,.completion-caret-mirror,#project-title,#active-file-path,#composer-context-file,.editor-tab-name';
  const rawContent = "textarea,code,pre:not(#build-log)";
  function update(node, field, current, write) {
    const previous = originals.get(node)?.get(field);
    const source = previous && current === previous.translated ? previous.source : current;
    const translated = translate(source);
    if (translated === current && !previous) return;
    if (translated !== source) {
      if (!originals.has(node)) originals.set(node, new Map());
      originals.get(node).set(field, { source, translated });
    } else originals.get(node)?.delete(field);
    if (translated !== current) write(translated);
  }
  function visit(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      const parent = node.parentElement;
      if (!parent || parent.closest(excluded + "," + rawContent)) return;
      update(node, "text", node.data, value => {
        if (parent.matches("option:not([value])")) parent.value = parent.textContent;
        node.data = value;
      });
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE || node.matches(excluded)) return;
    for (const name of attributes) {
      if (node.hasAttribute(name)) update(node, name, node.getAttribute(name), value => node.setAttribute(name, value));
    }
    if (node.matches(rawContent)) return;
    for (const child of node.childNodes) visit(child);
  }

  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (!record.target.isConnected || record.target.parentElement?.closest(excluded + "," + rawContent)) continue;
      if (record.type === "childList") {
        if (record.target.matches(excluded + "," + rawContent)) continue;
        for (const node of record.addedNodes) visit(node);
      } else if (record.type === "attributes") {
        const node = record.target, name = record.attributeName;
        if (!node.matches(excluded) && node.hasAttribute(name)) {
          update(node, name, node.getAttribute(name), value => node.setAttribute(name, value));
        }
      } else visit(record.target);
    }
  });
  function render() {
    observer.disconnect();
    document.documentElement.lang = language;
    const select = document.getElementById("ui-language");
    if (select) select.value = language;
    visit(document.body);
    if (language !== "ko") observer.observe(document.body, { subtree: true, childList: true,
      characterData: true, attributes: true, attributeFilter: attributes });
  }
  document.addEventListener("change", event => {
    if (event.target.id !== "ui-language" || !columns.has(event.target.value)) return;
    language = event.target.value;
    try { localStorage.setItem(preference, language); } catch { /* Session-only preference. */ }
    render();
    window.dispatchEvent(new Event("studio-language-change"));
  });
  document.addEventListener("DOMContentLoaded", render, { once: true });
  window.studioI18n = { translate };
})();
