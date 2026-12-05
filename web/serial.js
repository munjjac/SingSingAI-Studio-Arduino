/* Local serial monitor. The visible monitor follows the selected board port. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { cursor: 0, entries: [], connected: false, port: "", selectedPort: "", polling: false, paused: false, busy: false, epoch: 0, previousConsole: true, operationError: "" };
  let inferredPort = "", connectingPort = "", baudForNextPort = null;
  let portDeselected = false, awaitPortList = false, autoConnectPending = false;
  const selectedPort = () => $("port-select").value || inferredPort;
  const ready = () => state.connected && state.port === selectedPort();
  const sentMessages = [];
  let historyIndex = 0, unsentMessage = "", currentBaud = 115200;
  const connectionHint = () => selectedPort() ? `${selectedPort()} · 연결 해제됨` : "상단에서 사용할 보드 포트를 선택하세요.";
  async function api(path, body) {
    const response = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "시리얼 요청을 처리하지 못했습니다.");
    return data;
  }
  function status(message, failed = false) {
    $("serial-status").textContent = message; $("serial-status").classList.toggle("failed", failed);
    $("serial-error").textContent = failed ? message : ""; $("serial-error").hidden = !failed;
    $("serial-connection-menu").querySelector("summary").title = message;
  }
  function error(error) { status(error.message, true); }
  function controls() {
    $("serial-connect").textContent = ready() ? "연결 해제" : "연결";
    $("serial-connect").disabled = state.busy || !selectedPort();
    $("serial-baud").disabled = state.busy || (state.connected && !ready());
    $("serial-send").disabled = !ready() || state.busy;
    $("serial-toggle").classList.toggle("serial-connected", ready());
    $("toolbar-serial")?.classList.toggle("serial-connected", ready());
    const port = selectedPort();
    $("serial-port").textContent = port || "선택된 포트 없음";
    const connecting = port && port === connectingPort;
    $("serial-connection-label").textContent = port ? `${port} · ${ready() ? "연결됨" : connecting ? "연결 중…" : "연결 해제됨"}` : "포트 미선택";
    $("serial-connection-menu").classList.toggle("connected", ready());
    $("serial-log").dataset.placeholder = ready() ? "수신 대기 중…" : connecting ? `${port}에 연결하는 중…` : connectionHint();
  }
  function draw() {
    if (state.paused) return;
    const fragment = document.createDocumentFragment();
    for (const entry of state.entries) {
      const span = document.createElement("span");
      span.className = `serial-${entry.direction}`;
      span.textContent = entry.direction === "tx" ? `\n${window.studioI18n.translate("[전송]")} ${entry.text}\n` : entry.text;
      span.title = `${entry.direction.toUpperCase()} · ${new Date(entry.time).toLocaleTimeString(document.documentElement.lang)}`;
      fragment.appendChild(span);
    }
    const log = $("serial-log"), previous = log.scrollTop;
    log.replaceChildren(fragment);
    log.scrollTop = $("serial-follow").checked ? log.scrollHeight : previous;
  }
  function render(data) {
    state.connected = data.connected;
    state.port = data.port || "";
    if (data.cursor < state.cursor) state.entries = []; // backend restarted
    if (data.truncated) state.entries = [];
    const ids = new Set(state.entries.map((entry) => entry.id));
    state.entries.push(...data.entries.filter((entry) => !ids.has(entry.id)));
    let length = state.entries.reduce((sum, entry) => sum + entry.text.length, 0);
    while (state.entries.length > 1024 || length > 262144) length -= state.entries.shift().text.length;
    state.cursor = data.cursor;
    const problem = state.operationError || data.error;
    status(problem || (data.connected ? `${data.port} · ${data.baud} baud · 수신 ${data.rx_bytes} B / 송신 ${data.tx_bytes} B` : connectionHint()), Boolean(problem));
    const baudSelect = $("serial-baud");
    if (Array.isArray(data.baud_rates) && baudSelect.dataset.rates !== data.baud_rates.join(",")) {
      const selected = baudSelect.value;
      baudSelect.replaceChildren(...data.baud_rates.map(rate => new Option(`${rate} baud`, String(rate))));
      baudSelect.value = selected;
      baudSelect.dataset.rates = data.baud_rates.join(",");
    }
    if (data.connected) {
      currentBaud = data.baud;
      baudSelect.value = String(data.baud);
    }
    controls(); draw();
  }
  async function poll() {
    if (state.polling || state.busy) return;
    state.polling = true;
    const epoch = state.epoch;
    try {
      const data = await api(`/api/serial?after=${state.cursor}`);
      if (epoch !== state.epoch) return;
      if (data.connected && !selectedPort() && !portDeselected && !$("serial-panel").hidden &&
          Array.from($("port-select").options).some(option => option.value === data.port)) {
        inferredPort = data.port;
      }
      render(data);
      await syncPort();
    } catch (err) { if (epoch === state.epoch) error(err); }
    finally { state.polling = false; }
  }
  function updatePortList() {
    const select = $("port-select");
    const available = Array.from(select.options, option => option.value).filter(Boolean);
    if (select.value || !available.includes(inferredPort)) inferredPort = "";
    if (awaitPortList && available.length) {
      if (!select.value && available.length === 1) inferredPort = available[0];
      awaitPortList = false;
    }
    return syncPort();
  }
  async function connect(port, automatic) {
    connectingPort = port;
    try {
      const body = { port };
      if (automatic) {
        body.auto_connect = true;
        let remembered;
        try { remembered = localStorage.getItem(`studio-serial-baud:${port}`); } catch {}
        if (baudForNextPort !== null) {
          rememberBaud(port, baudForNextPort);
          body.baud = baudForNextPort;
          baudForNextPort = null;
        } else if (remembered) body.baud = Number(remembered);
      } else body.baud = Number($("serial-baud").value);
      controls();
      render(await api("/api/serial/connect", body));
    } finally { connectingPort = ""; }
  }
  async function syncPort() {
    const port = selectedPort();
    if (state.selectedPort !== port) {
      portDeselected = !port;
      state.selectedPort = port; state.epoch += 1; state.operationError = "";
      autoConnectPending = !$("serial-panel").hidden && Boolean(port);
      sentMessages.length = 0; historyIndex = 0; unsentMessage = "";
      status(connectionHint());
    }
    controls();
    // A changed selection must never keep sending to the previous board.
    // If a connect/send is in flight, act() reconciles again when it finishes.
    if (state.busy || restoreSerialAfterUpload !== null) return;
    if (state.connected && state.port !== port && (port || portDeselected) && !state.operationError) {
      await act(async () => render(await api("/api/serial/disconnect", {})));
    } else if (autoConnectPending && port) {
      autoConnectPending = false;
      await act(() => connect(port, true));
    }
  }
  let restoreSerialAfterUpload = null;
  function selectPanel(panel) {
    const serial = panel === "serial", output = panel === "output";
    $("serial-panel").hidden = !serial;
    $("serial-toggle").hidden = !serial;
    $("console-content").hidden = !output;
    $("console-toggle").setAttribute("aria-expanded", String(output));
    $("menu-console").setAttribute("aria-pressed", String(output));
    $("serial-toggle").setAttribute("aria-expanded", String(serial));
    $("toolbar-serial").setAttribute("aria-expanded", String(serial));
    if (!serial) {
      $("serial-connection-menu").open = false;
      autoConnectPending = awaitPortList = false;
    }
  }
  async function show({ afterUpload = false } = {}) {
    if (restoreSerialAfterUpload !== null) return;
    if (!afterUpload && $("serial-panel").hidden) {
      state.previousConsole = !$("console-content").hidden;
      awaitPortList = !$("port-select").value;
      autoConnectPending = true;
      state.operationError = "";
    }
    selectPanel("serial");
    if (!afterUpload) await updatePortList();
    await poll();
  }
  function hide() {
    selectPanel(state.previousConsole ? "output" : null);
    $("toolbar-serial").focus();
  }
  function lockPanelSelection(locked) {
    for (const id of ["console-toggle", "serial-toggle", "toolbar-serial", "menu-serial"]) $(id).disabled = locked;
  }
  window.studioConsole = {
    showOutput() { selectPanel("output"); },
    beginUpload() {
      if (restoreSerialAfterUpload !== null) return;
      restoreSerialAfterUpload = !$("serial-panel").hidden;
      lockPanelSelection(true);
      selectPanel("output");
    },
    endUpload(success) {
      if (restoreSerialAfterUpload === null) return;
      const reopen = success && restoreSerialAfterUpload;
      restoreSerialAfterUpload = null;
      lockPanelSelection(false);
      if (reopen) show({ afterUpload: true });
    }
  };
  async function act(action) {
    if (state.busy) return;
    state.busy = true; state.operationError = ""; const epoch = ++state.epoch; controls();
    try { await action(); } catch (err) {
      if (epoch === state.epoch) { state.operationError = err.message; error(err); }
    }
    finally { state.busy = false; await syncPort(); }
  }
  $("menu-serial").addEventListener("click", () => show());
  $("serial-toggle").addEventListener("click", hide);
  $("toolbar-serial")?.addEventListener("click", () => $("serial-panel").hidden ? show() : hide());
  $("serial-close").addEventListener("click", hide);
  $("console-toggle").addEventListener("click", () => selectPanel($("console-content").hidden ? "output" : null));
  $("port-select").addEventListener("change", () => {
    inferredPort = ""; awaitPortList = false;
    syncPort();
  });
  document.addEventListener("studio:ports-updated", updatePortList);
  $("serial-connect").addEventListener("click", () => act(async () => {
    if (state.connected && ready()) render(await api("/api/serial/disconnect", {}));
    else {
      await connect(selectedPort(), false);
      $("serial-connection-menu").open = false;
    }
  }));
  function rememberBaud(port, baud) {
    try { localStorage.setItem(`studio-serial-baud:${port}`, String(baud)); } catch {}
  }
  $("serial-baud").addEventListener("change", () => {
    const baud = Number($("serial-baud").value), port = selectedPort();
    if (!ready()) {
      if (port) rememberBaud(port, baud);
      else baudForNextPort = baud;
      return;
    }
    act(async () => {
      try {
        render(await api("/api/serial/baud", {port, baud}));
        rememberBaud(port, baud);
      }
      catch (err) { $("serial-baud").value = String(currentBaud); throw err; }
    });
  });
  const input = $("serial-input");
  input.title = "Enter로 전송 · ↑↓로 전송 기록 탐색 · Esc로 입력 지우기";
  input.addEventListener("input", () => { historyIndex = sentMessages.length; });
  input.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    if (event.key === "Escape") {
      input.value = ""; historyIndex = sentMessages.length;
    } else if (sentMessages.length && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      if (historyIndex === sentMessages.length) unsentMessage = input.value;
      historyIndex = Math.min(sentMessages.length, Math.max(0, historyIndex + (event.key === "ArrowUp" ? -1 : 1)));
      input.value = sentMessages[historyIndex] ?? unsentMessage;
      input.setSelectionRange(input.value.length, input.value.length);
    } else return;
    event.preventDefault();
  });
  $("serial-send-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value, ending = $("serial-ending").value, port = selectedPort();
    if (!ready() || state.busy || (!text && ending === "none")) return;
    act(async () => {
      await api("/api/serial/send", {text, ending});
      if (port === selectedPort()) {
        if (text && text !== sentMessages.at(-1)) sentMessages.push(text);
        if (sentMessages.length > 100) sentMessages.shift();
        historyIndex = sentMessages.length;
        if (input.value === text) input.value = "";
      }
      render(await api(`/api/serial?after=${state.cursor}`));
    });
  });
  $("serial-pause").addEventListener("click", () => {
    state.paused = !state.paused;
    const label = state.paused ? "표시 계속" : "표시 일시정지";
    $("serial-pause").title = label; $("serial-pause").setAttribute("aria-label", label);
    $("serial-pause").innerHTML = state.paused ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m8 5 11 7-11 7Z"/></svg>' : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M8 5v14M16 5v14"/></svg>';
    $("serial-pause").setAttribute("aria-pressed", String(state.paused)); draw();
  });
  $("serial-clear").addEventListener("click", () => act(async () => { const data = await api("/api/serial/clear", {}); state.entries = []; $("serial-log").replaceChildren(); render(data); }));
  $("serial-save").addEventListener("click", () => {
    const text = state.entries.map((entry) => `[${entry.time}] ${entry.direction.toUpperCase()} ${entry.text}`).join("");
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = window.studioI18n.translate("시리얼-기록.txt"); anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  syncPort();
  setInterval(() => { if (!$("serial-panel").hidden && !document.hidden) poll(); }, 300);
})();
