"use strict";

// Arduino workbench chrome. Existing controls retain their event contracts.
(() => {
  const $ = id => document.getElementById(id);
  document.body.classList.add("workbench-v2");
  // Keep the shared live/comparison viewer outside the editor. It is mounted
  // inside its chat response when needed and parked before chat is rendered.
  const patchParking = document.createElement("div");
  patchParking.id = "patch-parking"; patchParking.hidden = true;
  document.body.append(patchParking); patchParking.append($("patch-panel"));
  const menu = $("file-menu").querySelector(".app-menu-content");
  const sketch = document.createElement("button");
  sketch.id = "export-sketch"; sketch.type = "button";
  sketch.innerHTML = 'Arduino 스케치 내보내기… <span>.ino</span>';
  menu.insertBefore(sketch, $("duplicate-project-button"));
  const openSketch = document.createElement("button"); openSketch.id = "open-sketch"; openSketch.type = "button";
  openSketch.innerHTML = 'Arduino 스케치 열기… <span>.ino</span>'; menu.insertBefore(openSketch, $("recent-projects-button"));
  const input = document.createElement("input"); input.type = "file"; input.accept = ".ino"; input.id = "sketch-file-input"; input.hidden = true; document.body.append(input);
  $("open-project-file").innerHTML = '프로젝트 열기… <span>Ctrl+O</span>';
  $("save-project-file").title = "코드·대화·코드 버전을 함께 .hwstudio 파일에 저장합니다.";
  menu.insertAdjacentHTML("beforeend", '<p class="menu-footnote">프로젝트는 대화와 버전까지 보관합니다.<br>Arduino IDE에서 열려면 스케치를 내보내세요.</p>');
  const view = $("view-menu").querySelector(".app-menu-content");
  view.insertAdjacentHTML("afterbegin", '<button id="menu-chat" type="button">채팅</button><button id="menu-diff" type="button">코드 변경 비교</button>');

  const panel = document.querySelector(".assistant-panel");
  panel.setAttribute("aria-label", "채팅과 코드 버전");
  const heading = document.querySelector(".chat-heading");
  heading.querySelector("h2").remove();
  const tabs = document.createElement("div"); tabs.className = "assistant-tabs";
  tabs.setAttribute("role", "tablist"); tabs.setAttribute("aria-label", "작업 기록");
  tabs.innerHTML = '<button id="assistant-chat-tab" type="button" role="tab" aria-selected="true" aria-controls="chat-messages">채팅</button>';
  const versions = $("history-button");
  versions.setAttribute("role", "tab"); versions.setAttribute("aria-selected", "false");
  versions.innerHTML = '코드 버전 <span id="revision-count">0</span>';
  tabs.append(versions); heading.prepend(tabs);
  const ai = $("open-ai-connection");
  ai.title = "로컬 모델 또는 API 연결 설정";
  ai.innerHTML = '<span class="status-dot"></span><span id="composer-model-label">로컬 모델</span><span class="studio-icon icon-gear" aria-hidden="true"></span>';
  const composer = document.querySelector(".chat-composer");
  const footer = document.createElement("div"); footer.className = "composer-model-row";
  footer.append(ai); footer.insertAdjacentHTML("beforeend", '<span id="composer-shortcut-hint">Enter 전송 · Shift+Enter 줄바꿈</span>'); composer.append(footer);
  $("prompt").setAttribute("aria-describedby", "composer-shortcut-hint");
  $("prompt").setAttribute("enterkeyhint", "send");
  const context = document.createElement("div"); context.className = "composer-context";
  context.innerHTML = '<span class="sketch-context">.ino</span><span id="composer-context-file">sketch.ino</span><span id="composer-context-board"></span>';
  composer.prepend(context);
  $("generate-button").innerHTML = '<span>전송</span>';
  $("clear-chat").textContent = "대화 기록 비우기";
  const more = document.createElement("details"); more.className = "chat-more app-menu";
  more.innerHTML = '<summary aria-label="채팅 관리" title="채팅 관리">···</summary><div class="app-menu-content"></div>';
  more.querySelector("div").append($("clear-chat")); heading.append(more);
  document.querySelector(".chat-heading-actions").remove();
  const navigation = document.createElement("div"); navigation.id = "chat-navigation";
  navigation.innerHTML = '<details id="conversation-menu"><summary>대화 목록 <span id="conversation-count">0</span></summary><div class="conversation-dropdown"><div class="conversation-dropdown-heading">이 프로젝트의 요청</div><div id="conversation-list"></div></div></details><button id="latest-chat" class="quiet-button" type="button">최근 대화로</button>';
  $("chat-messages").before(navigation);
  $("revision-panel").setAttribute("role", "tabpanel");
  $("chat-messages").setAttribute("role", "tabpanel");
  $("revision-panel").querySelector("h3").textContent = "코드 타임라인";
  $("revision-panel").querySelector("p").textContent = "변경을 먼저 확인하고 원하는 버전으로 복원하세요. 이후 기록도 남습니다.";
  $("checkpoint-button").textContent = "현재 코드 보관";
  $("current-version").title = "현재 편집 중인 코드의 기준 버전";
  $("new-file-path").value = "functions.ino";
  $("new-file-path").placeholder = "functions.ino 또는 sensor.cpp";
  $("studio-framework").textContent = "Arduino";
  $("benchmark-button").hidden = true;

  // A sketch is the main surface; optional project tools live in dialogs.
  document.body.classList.add("arduino-simple");
  document.querySelector(".hardware-panel").hidden = true;
  $("resize-left").hidden = true; $("studio-explorer-toggle").hidden = true;
  const appearance = document.createElement("section"); appearance.className = "settings-section";
  appearance.innerHTML = `<h3>편집 화면</h3>
    <label class="field-label" for="ui-language">화면 언어</label>
    <select id="ui-language">
      <option value="ko" lang="ko" translate="no">한국어</option>
      <option value="en" lang="en" translate="no">English</option>
      <option value="zh-CN" lang="zh-CN" translate="no">简体中文</option>
    </select>
    <label class="field-label" for="theme-select">테마</label>`;
  appearance.append($("theme-select"));
  appearance.append($("show-changes").closest("label"), $("follow-stream").closest("label"));
  document.querySelector(".settings-content").prepend(appearance);
  document.querySelector('.header-actions label[for="theme-select"]')?.remove();
  $("menu-theme-light").hidden = true; $("menu-theme-dark").hidden = true;
  $("view-menu").querySelector("hr")?.remove();

  const toolDialog = document.createElement("dialog"); toolDialog.id = "sketch-tools-dialog"; toolDialog.className = "settings-dialog sketch-tools-dialog";
  toolDialog.setAttribute("aria-labelledby", "sketch-tools-title");
  toolDialog.innerHTML = '<div class="dialog-heading"><h2 id="sketch-tools-title">라이브러리 관리</h2><button id="close-sketch-tools" type="button" class="quiet-button">닫기</button></div><div class="sketch-tools-content"></div>';
  toolDialog.querySelector(".sketch-tools-content").append($("libraries-panel"), $("studio-devices")); document.body.append(toolDialog);
  $("close-sketch-tools").addEventListener("click", () => toolDialog.close());
  window.studioShowSidebar = tab => {
    if (tab === "files") { $("sketch-tabs-menu").open = true; return; }
    $("libraries-panel").hidden = tab !== "libraries"; $("studio-devices").hidden = tab !== "devices";
    $("sketch-tools-title").textContent = tab === "libraries" ? "라이브러리 관리" : "장치 연결";
    if (!toolDialog.open) toolDialog.showModal();
  };
  $("menu-libraries").insertAdjacentHTML("afterend", '<button id="menu-devices" type="button">장치 연결…</button>');
  $("menu-devices").addEventListener("click", () => window.studioShowSidebar("devices"));
  $("studio-add-device").addEventListener("click", () => toolDialog.close());

  const tabMenu = document.createElement("details"); tabMenu.id = "sketch-tabs-menu"; tabMenu.className = "app-menu sketch-tabs-menu";
  tabMenu.innerHTML = '<summary aria-label="스케치 탭 목록" title="스케치 탭 목록">⌄</summary><div class="app-menu-content"></div>';
  const filesPanel = $("files-panel"); filesPanel.hidden = false; tabMenu.querySelector("div").append(filesPanel);
  const top = document.querySelector(".editor-top");
  top.append(tabMenu); top.insertBefore($("new-file-button"), tabMenu);
  $("new-file-button").title = "새 탭"; $("new-file-button").setAttribute("aria-label", "새 탭");
  $("files-panel").querySelector("h1").textContent = "스케치 탭";
  $("file-tree").addEventListener("click", event => { if (event.target.closest("[data-file]")) tabMenu.open = false; });

  const bar = document.querySelector(".project-bar");
  bar.prepend($("compile-button"), $("upload-button"), $("board-select"), $("port-select"), $("board-manager-button"), $("refresh-ports"), $("save-state"));
  const utilities = document.createElement("div"); utilities.className = "toolbar-utilities";
  utilities.append(document.querySelector(".board-connection"));
  utilities.insertAdjacentHTML("beforeend", '<button id="toolbar-serial" class="quiet-button" type="button" title="시리얼 모니터" aria-label="시리얼 모니터" aria-expanded="false" aria-controls="serial-panel"><span class="studio-icon icon-display" aria-hidden="true"></span></button>');
  bar.append(utilities);
  // Both tabs share one resizable area so switching never changes editor height.
  const consoleDock = document.createElement("div"); consoleDock.className = "console-dock";
  $("console-content").before(consoleDock);
  consoleDock.append($("console-content"), $("serial-panel"));
  // Serial tools live beside the tabs; the dock is mostly received text.
  const serialTools = document.createElement("div"); serialTools.className = "serial-toolbar";
  const connectionMenu = document.createElement("details"); connectionMenu.id = "serial-connection-menu";
  connectionMenu.innerHTML = '<summary aria-label="시리얼 연결 설정" title="선택한 보드 포트 연결"><span class="serial-connection-dot" aria-hidden="true"></span><span id="serial-connection-label">포트 미선택</span><span aria-hidden="true">⌄</span></summary><div class="serial-connection-popup"><strong>시리얼 연결</strong><span>모니터를 열면 선택한 포트에 자동 연결합니다.</span></div>';
  const connectionPopup = connectionMenu.querySelector(".serial-connection-popup");
  const serialControls = document.querySelector(".serial-controls");
  const sendRow = $("serial-send-form");
  sendRow.insertBefore($("serial-baud"), $("serial-send"));
  $("serial-baud").title = "Serial.begin()과 같은 통신 속도를 선택하세요.";
  for (const option of $("serial-baud").options) { const value = option.value; option.value = value; option.textContent = `${value} baud`; }
  $("serial-ending").title = "전송할 줄 끝 문자";
  $("serial-input").placeholder = "메시지 입력 · Enter로 전송";
  connectionPopup.append(serialControls, $("serial-status"));
  const icon = path => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
  const serialIcons = {
    "serial-pause": ["표시 일시정지", '<path d="M8 5v14M16 5v14"/>'],
    "serial-clear": ["수신·송신 기록 지우기", '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"/>'],
    "serial-save": ["시리얼 기록 저장", '<path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4"/>'],
    "serial-close": ["시리얼 모니터 접기", '<path d="m6 9 6 6 6-6"/>']
  };
  serialTools.append(connectionMenu);
  const serialActions = document.createElement("div"); serialActions.className = "serial-quick-actions";
  serialTools.append(serialActions);
  const follow = $("serial-follow"), followLabel = follow.closest("label");
  followLabel.className = "serial-icon-toggle"; followLabel.title = "자동 스크롤";
  follow.setAttribute("aria-label", "자동 스크롤"); followLabel.replaceChildren(follow);
  followLabel.insertAdjacentHTML("beforeend", icon('<path d="M5 5h9M5 10h9M5 15h5M18 5v14m-3-3 3 3 3-3"/>'));
  serialActions.append(followLabel);
  for (const [id, [label, path]] of Object.entries(serialIcons)) {
    const button = $(id); button.innerHTML = icon(path); button.title = label; button.setAttribute("aria-label", label); button.classList.add("serial-icon-button");
    serialActions.append(button);
  }
  document.querySelector(".console-heading").append(serialTools);
  document.querySelector(".serial-status-row").remove(); document.querySelector(".serial-actions").remove();
  $("serial-panel").prepend(sendRow);
  const serialError = document.createElement("div"); serialError.id = "serial-error"; serialError.setAttribute("role", "alert"); serialError.hidden = true;
  sendRow.after(serialError);
  $("serial-log").dataset.placeholder = "상단에서 보드 포트를 선택하면 시리얼 모니터에도 자동으로 반영됩니다.";
  connectionMenu.addEventListener("keydown", event => { if (event.key === "Escape") { connectionMenu.open = false; connectionMenu.querySelector("summary").focus(); } });
  document.addEventListener("pointerdown", event => { if (!connectionMenu.contains(event.target)) connectionMenu.open = false; });
  const consoleResize = document.createElement("div");
  consoleResize.id = "resize-console"; consoleResize.tabIndex = 0;
  consoleResize.setAttribute("role", "separator");
  consoleResize.setAttribute("aria-orientation", "horizontal");
  consoleResize.setAttribute("aria-label", "출력·시리얼 모니터 높이 조절");
  consoleResize.setAttribute("aria-controls", "console-content serial-panel");
  consoleResize.title = "드래그하여 패널 높이 조절 · 두 번 클릭하면 기본 높이";
  document.querySelector(".console-heading").before(consoleResize);
  const codePanel = document.querySelector(".code-panel");
  new ResizeObserver(() => {
    const narrow = codePanel.clientWidth < 520;
    const target = narrow ? connectionPopup : serialTools;
    if (serialActions.parentElement !== target) target.append(serialActions);
    connectionPopup.style.width = `${Math.min(330, codePanel.clientWidth - 18)}px`;
    $("serial-panel").classList.toggle("serial-narrow", narrow);
  }).observe(codePanel);
  const consoleHeightKey = "hardware-studio.console-height";
  const defaultConsoleHeight = 220, minConsoleHeight = 160;
  let preferredConsoleHeight = defaultConsoleHeight, consoleDrag = null;
  try {
    const saved = Number(localStorage.getItem(consoleHeightKey));
    if (Number.isFinite(saved) && saved >= minConsoleHeight) preferredConsoleHeight = saved;
  } catch (_) { /* Resizing still works when storage is unavailable. */ }
  const editorSurface = codePanel.querySelector(".editor-container");
  const fixedConsoleSiblings = [...codePanel.children].filter(child => child !== consoleDock && child !== editorSurface && child !== consoleResize);
  const maxConsoleHeight = () => {
    const fixedHeight = 7 + fixedConsoleSiblings.reduce((sum, child) => sum + child.getBoundingClientRect().height, 0);
    const editorMinimum = parseFloat(getComputedStyle(editorSurface).minHeight) || 120;
    return Math.max(minConsoleHeight, Math.floor(Math.min(codePanel.clientHeight * .65, codePanel.clientHeight - fixedHeight - editorMinimum)));
  };
  const applyConsoleHeight = () => {
    const max = maxConsoleHeight();
    const height = Math.max(minConsoleHeight, Math.min(max, preferredConsoleHeight));
    consoleDock.style.height = `${height}px`;
    consoleResize.setAttribute("aria-valuemin", String(minConsoleHeight));
    consoleResize.setAttribute("aria-valuemax", String(max));
    consoleResize.setAttribute("aria-valuenow", String(height));
    consoleResize.setAttribute("aria-valuetext", `${height}px`);
  };
  const rememberConsoleHeight = () => {
    try { localStorage.setItem(consoleHeightKey, String(preferredConsoleHeight)); } catch (_) {}
  };
  const setConsoleHeight = height => {
    preferredConsoleHeight = Math.max(minConsoleHeight, Math.min(maxConsoleHeight(), Math.round(height)));
    applyConsoleHeight();
  };
  consoleResize.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    event.preventDefault(); consoleResize.focus({preventScroll:true});
    consoleDrag = {id:event.pointerId, y:event.clientY, height:consoleDock.getBoundingClientRect().height};
    consoleResize.setPointerCapture(event.pointerId);
    consoleResize.classList.add("dragging"); document.body.classList.add("resizing-console");
  });
  consoleResize.addEventListener("pointermove", event => {
    if (consoleDrag?.id === event.pointerId) setConsoleHeight(consoleDrag.height + consoleDrag.y - event.clientY);
  });
  const finishConsoleResize = event => {
    if (consoleDrag?.id !== event.pointerId) return;
    consoleDrag = null;
    consoleResize.classList.remove("dragging"); document.body.classList.remove("resizing-console");
    if (consoleResize.hasPointerCapture(event.pointerId)) consoleResize.releasePointerCapture(event.pointerId);
    rememberConsoleHeight();
  };
  for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) consoleResize.addEventListener(event, finishConsoleResize);
  consoleResize.addEventListener("dblclick", () => { setConsoleHeight(defaultConsoleHeight); rememberConsoleHeight(); });
  consoleResize.addEventListener("keydown", event => {
    const step = event.shiftKey ? 40 : 10;
    const height = Number(consoleResize.getAttribute("aria-valuenow"));
    const next = {ArrowUp:height + step, ArrowDown:height - step, Home:minConsoleHeight, End:maxConsoleHeight()}[event.key];
    if (next === undefined) return;
    event.preventDefault(); setConsoleHeight(next); rememberConsoleHeight();
  });
  const consoleLayoutObserver = new ResizeObserver(applyConsoleHeight);
  consoleLayoutObserver.observe(codePanel);
  fixedConsoleSiblings.forEach(child => consoleLayoutObserver.observe(child));
  applyConsoleHeight();
  $("project-start-button").innerHTML = '새 스케치 <span>Ctrl+N</span>';
  $("open-sketch").innerHTML = '스케치 열기… <span>Ctrl+O</span>';
  $("open-project-file").innerHTML = '프로젝트 백업 열기… <span>.hwstudio</span>';
  $("save-project-file").innerHTML = '저장 <span>Ctrl+S</span>';
  $("save-project-file").title = "Arduino 스케치(.ino) 저장";
  $("save-project-as").innerHTML = '다른 이름으로 저장… <span>Ctrl+Shift+S</span>';
  $("export-sketch").innerHTML = '스케치 사본 내보내기… <span>.ino</span>';
  $("export-sketch").insertAdjacentHTML("afterend", '<button id="backup-project" type="button">대화·버전 포함 백업… <span>.hwstudio</span></button>');
  $("file-menu").querySelector(".menu-footnote").textContent = "저장은 .ino 스케치를 만듭니다. 대화와 버전까지 옮기려면 프로젝트 백업을 사용하세요.";
  $("menu-new-file").textContent = "새 탭…";
  $("new-file-dialog").querySelector("h2").textContent = "새 탭";
  $("new-file-dialog").querySelector("label").textContent = "탭 파일 이름";
  $("new-file-dialog").querySelector("p").textContent = "추가 스케치(.ino), 소스(.cpp, .c), 헤더(.h, .hpp)를 만들 수 있습니다.";
  $("new-file-dialog").querySelector('[type="submit"]').textContent = "탭 만들기";
  const naming = document.createElement("dialog"); naming.id = "sketch-name-dialog"; naming.className = "project-start-dialog";
  naming.setAttribute("aria-labelledby", "sketch-name-title");
  naming.innerHTML = '<form method="dialog"><div class="dialog-heading"><h2 id="sketch-name-title">스케치 저장</h2></div><div class="settings-content"><label class="field-label" for="sketch-save-name">스케치 이름</label><input id="sketch-save-name" placeholder="Blink" required pattern="[A-Za-z][A-Za-z0-9_]{0,47}" maxlength="48" title="영문자로 시작하고 영문·숫자·밑줄을 사용하세요."><p class="supporting">같은 이름의 폴더와 .ino 파일로 저장합니다.</p><div class="dialog-buttons"><button value="cancel" formnovalidate class="button button-secondary">취소</button><button value="save" class="button button-primary">저장</button></div></div></form>';
  document.body.append(naming);
  window.requestSketchName = current => new Promise(resolve => {
    $("sketch-save-name").value = current || ""; naming.returnValue = "";
    naming.addEventListener("close", () => resolve(naming.returnValue === "save" ? $("sketch-save-name").value.trim() : null), {once:true});
    naming.showModal(); $("sketch-save-name").focus(); $("sketch-save-name").select();
  });
})();
