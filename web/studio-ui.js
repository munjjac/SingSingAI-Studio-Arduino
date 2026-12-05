"use strict";

// Keep the existing editor, serial monitor and version history mounted. Only
// reorganize their containers; their IDs and event contracts stay unchanged.
(() => {
  const $ = (id) => document.getElementById(id);
  const icon = (name) => `<span class="studio-icon icon-${name}" aria-hidden="true"></span>`;
  const workbench = $("workbench"), assistant = document.querySelector(".assistant-panel");
  workbench.insertBefore(document.querySelector(".code-panel"), assistant);
  workbench.insertBefore($("resize-right"), assistant);
  document.querySelector(".explorer-title").outerHTML = `<nav class="studio-sidebar-tabs" aria-label="프로젝트 탐색"><button data-sidebar="files" aria-selected="true">파일</button><button data-sidebar="devices" aria-selected="false">장치</button><button data-sidebar="libraries" aria-selected="false">라이브러리</button></nav>`;
  const side = document.querySelector(".hardware-panel");
  const device = document.createElement("section");
  device.id = "studio-devices"; device.className = "studio-sidebar-content"; device.hidden = true;
  device.innerHTML = `<h2>연결된 장치</h2><p class="supporting">핀과 부품을 대화로 알려주면 연결 정보를 함께 관리합니다.</p><div id="studio-device-list"></div><button id="studio-add-device" class="button button-secondary" type="button">${icon("plus-lg")} 장치 연결 요청</button>`;
  side.append(device);
  side.append($("libraries-panel")); $("libraries-panel").hidden = true;
  const summary = document.createElement("section"); summary.className = "studio-connection-summary";
  summary.innerHTML = `<h3>연결 정보</h3><div>${icon("cpu")}<span>보드</span><strong id="studio-board-name">확인 중</strong></div><div>${icon("plug")}<span>포트</span><strong id="studio-port-name">선택 안 함</strong></div><div>${icon("lightbulb")}<span>장치</span><strong id="studio-assignment-count">0개</strong></div>`;
  side.append(summary);
  const heading = document.querySelector(".chat-heading");
  heading.querySelector("h2").innerHTML = icon("stars") + " AI 도우미";
  $("clear-chat").setAttribute("aria-label", "대화 지우기");
  const aiButton = document.createElement("button"); aiButton.id = "open-ai-connection";
  aiButton.type = "button"; aiButton.className = "button button-secondary";
  aiButton.innerHTML = icon("gear") + " AI 설정"; heading.prepend(aiButton);
  $("history-button").classList.add("studio-history-button");
  document.querySelector(".editor-top").insertBefore($("history-button"), $("change-view-toggle"));
  $("change-view-toggle").textContent = "변경 비교";
  document.querySelector(".local-label").innerHTML = `<span class="status-dot"></span><span id="studio-ai-mode">로컬 모델</span>`;
  $("compile-button").textContent = "컴파일";
  $("new-file-button").innerHTML = icon("plus-lg");
  $("refresh-files").innerHTML = icon("arrow-clockwise");
  $("refresh-ports").innerHTML = icon("arrow-clockwise");
  $("project-title").textContent = "Arduino 작업실";
  document.querySelector(".brand").insertAdjacentHTML("beforeend", `<span id="studio-framework" class="studio-framework">Arduino 호환</span>`);
  document.querySelector(".header-actions").insertAdjacentHTML("afterbegin", `<button id="studio-explorer-toggle" class="quiet-button" type="button" aria-pressed="false" title="탐색기 접기">${icon("layout-sidebar")}</button>`);
  const settings = document.querySelector(".settings-content");
  const localSection = $("model-select").closest("section");
  localSection.id = "ai-local-fields";
  localSection.querySelector("h3").textContent = "로컬 모델";
  const modelLabel = localSection.querySelector('label[for="model-select"]');
  modelLabel.className = "field-label"; modelLabel.textContent = "모델";
  settings.insertAdjacentHTML("afterbegin", `<section class="settings-section"><h3>AI 연결</h3><p class="supporting">이 PC의 모델 또는 API 서버를 선택합니다.</p><button id="settings-open-ai" type="button" class="button button-secondary full-width">${icon("stars")} 로컬 모델 · API 설정</button></section>`);
  const dialog = document.createElement("dialog"); dialog.id = "ai-connection-dialog";
  dialog.className = "ai-connection-dialog"; dialog.setAttribute("aria-labelledby", "ai-connection-title");
  dialog.innerHTML = `<div class="dialog-heading"><h2 id="ai-connection-title">AI 연결 설정</h2><button id="close-ai-connection" class="quiet-button" type="button" aria-label="AI 연결 설정 닫기">${icon("x-lg")}</button></div>
    <div class="ai-dialog-body"><div class="ai-mode-switch" role="group" aria-label="AI 실행 방식"><button id="ai-mode-local" type="button" aria-pressed="true">${icon("display")} 로컬 모델</button><button id="ai-mode-api" type="button" aria-pressed="false">${icon("cloud")} API</button></div>
    <section id="ai-api-fields" class="settings-section" hidden><h3>API 연결</h3><label class="field-label" for="ai-provider">제공 서비스</label><select id="ai-provider"><option value="openai">OpenAI (ChatGPT)</option><option value="deepseek">DeepSeek</option><option value="compatible">기타 OpenAI 호환 API</option></select>
    <div id="ai-custom-server"><label class="field-label" for="ai-base-url">서버 주소</label><input id="ai-base-url" type="url" spellcheck="false" autocomplete="off" placeholder="https://api.example.com/v1"></div>
    <label class="field-label" for="ai-api-key">API 키</label><div class="ai-key-row"><input id="ai-api-key" type="password" autocomplete="new-password" spellcheck="false" placeholder="API 키 입력"><button id="ai-show-key" class="quiet-button" type="button" aria-pressed="false">보기</button></div><div class="ai-key-hint"><span id="ai-key-status">저장된 키 없음</span><button id="ai-clear-key" class="quiet-button" type="button">키 삭제</button></div>
    <div class="ai-model-heading"><label class="field-label" for="ai-model-list">사용할 모델</label><button id="ai-load-models" class="button button-secondary" type="button">모델 목록 불러오기</button></div><select id="ai-model-list" aria-label="사용할 API 모델"></select>
    <div id="ai-manual-model"><label class="field-label" for="ai-api-model">모델 ID 직접 입력</label><input id="ai-api-model" type="text" spellcheck="false" autocomplete="off" placeholder="서비스에서 제공하는 모델 ID"></div>
    <details id="ai-advanced" class="ai-advanced"><summary>API 호환성 설정</summary><label><input id="ai-json-mode" type="checkbox" checked> JSON 응답 형식 사용</label><label class="field-label" for="ai-token-parameter">출력 토큰 설정</label><select id="ai-token-parameter"><option value="max_tokens">max_tokens · 호환 API</option><option value="max_completion_tokens">max_completion_tokens · OpenAI</option></select><p class="supporting">Chat Completions 스트리밍 API를 지원하는 서버를 사용하세요.</p></details></section>
    <p id="ai-privacy-note" class="ai-privacy-note"></p><p id="ai-connection-result" class="ai-connection-result" role="status" aria-live="polite"></p>
    <div class="ai-dialog-actions"><button id="test-ai-connection" class="button button-secondary" type="button">연결 테스트</button><button id="save-ai-connection" class="button button-primary" type="button">설정 저장</button></div><p id="ai-test-note" class="supporting">연결 테스트는 로컬 모델을 실제로 준비합니다.</p></div>`;
  document.body.append(dialog);
  $("ai-api-fields").before(localSection);
  $("gpu-support-dialog").querySelector(".dialog-buttons").insertAdjacentHTML("afterbegin", '<button id="gpu-open-api" class="button button-secondary" type="button">API 사용 설정</button>');
  document.querySelector(".chat-welcome h3").textContent = "어떤 동작을 만들까요?";
  document.querySelector(".welcome-icon").innerHTML = icon("stars");
  const projectName = $("project-title");
  const projectLabel = document.createElement("div"); projectLabel.className = "studio-project-label";
  projectLabel.innerHTML = '<span>프로젝트</span>'; projectLabel.append(projectName);
  document.querySelector(".project-bar").prepend(projectLabel);
  const uploads = $("upload-mode");
  const uploadSettings = $("upload-policy").closest("section");
  uploadSettings.append(uploads);
  uploadSettings.querySelector("p.supporting").textContent = "자동 업로드를 선택해도 포트는 직접 지정해야 합니다.";
  const asideTab = (tab) => {
    document.querySelectorAll("[data-sidebar]").forEach(button => button.setAttribute("aria-selected", String(button.dataset.sidebar === tab)));
    $("files-panel").hidden = tab !== "files"; $("studio-devices").hidden = tab !== "devices"; $("libraries-panel").hidden = tab !== "libraries";
  };
  document.querySelectorAll("[data-sidebar]").forEach(button => button.addEventListener("click", () => asideTab(button.dataset.sidebar)));
  $("studio-explorer-toggle").addEventListener("click", () => {
    const collapsed = document.body.classList.toggle("explorer-collapsed");
    $("studio-explorer-toggle").setAttribute("aria-pressed", String(collapsed));
  });
  window.studioShowSidebar = (tab) => {
    document.body.classList.toggle("explorer-collapsed", window.innerWidth <= 1080);
    asideTab(tab);
  };
})();

window.createAIConnection = ({ $, state, api, refreshStatus, saveProject, renderHardwareSupport, esc, toast }) => {
  let saved = null, mode = "local", pending = false, clearKey = false, dirty = false;
  const dialog = $("ai-connection-dialog");
  let models = [];
  let modelRequest = 0, loadingModels = false;
  const provider = () => $("ai-provider").value;
  const official = () => provider() !== "compatible";
  const chosenModel = () => official() ? $("ai-model-list").value : $("ai-api-model").value.trim();
  function showModels(ids, selected) {
    models = ids;
    const list = $("ai-model-list");
    list.replaceChildren(new Option(ids.length ? "모델 선택" : "모델 목록을 불러오세요", ""));
    for (const id of ids) list.add(new Option(id, id));
    list.value = ids.includes(selected) ? selected : "";
    $("ai-api-model").value = selected;
    updateControls();
  }
  function updateControls() {
    const profile = saved?.profiles[provider()];
    const hasKey = Boolean($("ai-api-key").value || (profile?.key_saved && !clearKey));
    $("ai-load-models").disabled = pending || loadingModels || (official() && !hasKey);
    $("ai-load-models").textContent = loadingModels ? "불러오는 중…" : "모델 목록 불러오기";
    $("ai-model-list").disabled = pending || !models.length;
    const needsModel = mode === "api" && !chosenModel();
    $("test-ai-connection").disabled = pending || needsModel || (mode === "api" && official() && !hasKey);
    $("save-ai-connection").disabled = pending || needsModel || (mode === "api" && official() && !hasKey && !clearKey);
  }
  function setMode(value) {
    cancelModelLookup();
    mode = value;
    $("ai-mode-local").setAttribute("aria-pressed", String(value === "local"));
    $("ai-mode-api").setAttribute("aria-pressed", String(value === "api"));
    $("ai-local-fields").hidden = value !== "local"; $("ai-api-fields").hidden = value !== "api";
    $("ai-privacy-note").textContent = value === "local" ? "코드와 대화를 이 PC에서 처리합니다." : "요청에 필요한 코드와 대화를 선택한 서버로 전송합니다. API 키는 프로젝트 파일에 포함하지 않습니다.";
    $("ai-test-note").textContent = value === "local" ? "연결 테스트는 로컬 모델을 실제로 준비합니다." : "연결 테스트는 짧은 응답을 요청하며 API 사용량이 발생할 수 있습니다.";
    updateControls();
  }
  function fillProfile(name, ids = []) {
    cancelModelLookup();
    const data = saved.profiles[name];
    clearKey = false;
    $("ai-provider").value = name; $("ai-base-url").value = data.base_url;
    $("ai-api-key").value = "";
    $("ai-api-key").type = "password"; $("ai-show-key").textContent = "보기"; $("ai-show-key").setAttribute("aria-pressed", "false");
    $("ai-api-key").placeholder = data.key_saved ? "저장된 키 유지 · 변경할 때만 입력" : (official() ? "서비스에서 발급받은 API 키" : "API 키 입력 (인증 없는 서버는 비워 둠)");
    $("ai-key-status").textContent = data.key_saved ? "키 저장됨 · 이 PC에서만 사용" : "저장된 키 없음";
    $("ai-json-mode").checked = data.json_mode; $("ai-token-parameter").value = data.token_parameter;
    for (const id of ["ai-custom-server", "ai-manual-model", "ai-advanced"]) $(id).hidden = official();
    showModels(data.api_model && !ids.includes(data.api_model) ? [data.api_model, ...ids] : ids, data.api_model);
  }
  function fill(data, ids = []) {
    saved = data; dirty = false;
    const fresh = data.mode === "local" && data.provider === "compatible" && !data.api_model && !data.key_saved && data.base_url === data.profiles.openai.base_url;
    fillProfile(fresh ? "openai" : data.provider, ids);
    setMode(data.mode);
  }
  function payload() {
    if (mode === "local") return { mode, local_model: $("model-select").value };
    return { mode, provider: provider(), base_url: $("ai-base-url").value.trim(), api_model: chosenModel(),
      api_key: $("ai-api-key").value, clear_key: clearKey, json_mode: $("ai-json-mode").checked,
      token_parameter: $("ai-token-parameter").value, local_model: $("model-select").value };
  }
  function busy(value, action = "") {
    if (value) cancelModelLookup();
    pending = value;
    dialog.querySelectorAll("button,input,select").forEach(el => el.disabled = value);
    $("test-ai-connection").textContent = value && action === "test" ? "연결 확인 중…" : "연결 테스트";
    $("save-ai-connection").textContent = value && action === "save" ? "저장 중…" : "설정 저장";
    updateControls();
  }
  function result(message, success = false) {
    $("ai-connection-result").textContent = message;
    $("ai-connection-result").dataset.success = String(success);
  }
  function cancelModelLookup() {
    modelRequest++; loadingModels = false;
  }
  function loadSavedModels() {
    if (mode === "api" && official() && saved?.profiles[provider()].key_saved && !clearKey && !$("ai-api-key").value) loadModels();
  }
  async function loadModels() {
    const body = payload();
    const request = ++modelRequest;
    loadingModels = true; updateControls(); result("");
    try {
      const response = await api("/api/ai-connection/models", { method: "POST", body });
      if (request !== modelRequest) return;
      const ids = response.models;
      const current = chosenModel();
      const selection = ids.includes(current) || (!official() && current) ? current : ids.length === 1 ? ids[0] : "";
      showModels(ids, selection);
      result(ids.length ? `사용 가능한 모델 ${ids.length}개를 불러왔습니다.` : "이 키로 사용할 수 있는 텍스트 생성 모델이 없습니다.", Boolean(ids.length));
    } catch (error) { if (request === modelRequest) result(error.message); }
    finally { if (request === modelRequest) { loadingModels = false; updateControls(); } }
  }
  async function open() {
    if (pending || state.busy) return toast("현재 작업이 끝난 뒤 AI 설정을 변경하세요.");
    try {
      fill(await api("/api/ai-connection")); result("");
      if ($("settings-dialog").open) $("settings-dialog").close();
      if (!dialog.open) dialog.showModal();
      loadSavedModels();
    } catch (error) { toast(error.message); }
  }
  for (const id of ["open-ai-connection", "settings-open-ai"]) $(id).addEventListener("click", open);
  $("gpu-open-api").addEventListener("click", async () => { $("gpu-support-dialog").close(); await open(); if (dialog.open && mode !== "api") { setMode("api"); loadSavedModels(); } });
  $("close-ai-connection").addEventListener("click", () => { if (!pending) dialog.close(); });
  dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
  dialog.addEventListener("close", () => { cancelModelLookup(); $("ai-api-key").value = ""; dirty = false; });
  dialog.addEventListener("input", () => { dirty = true; result(""); updateControls(); });
  for (const choice of ["local", "api"]) $("ai-mode-" + choice).addEventListener("click", () => { setMode(choice); dirty = true; result(""); loadSavedModels(); });
  $("ai-provider").addEventListener("change", () => {
    fillProfile(provider()); dirty = true; result(""); loadSavedModels();
  });
  $("ai-load-models").addEventListener("click", loadModels);
  $("ai-model-list").addEventListener("change", () => { $("ai-api-model").value = $("ai-model-list").value; updateControls(); });
  $("ai-api-key").addEventListener("input", () => {
    cancelModelLookup();
    clearKey = false;
    const previous = saved.profiles[provider()];
    const keep = !$("ai-api-key").value && previous.base_url === $("ai-base-url").value.trim().replace(/\/$/, "");
    const selected = keep ? previous.api_model : "";
    showModels(selected ? [selected] : [], official() ? selected : $("ai-api-model").value);
    $("ai-key-status").textContent = $("ai-api-key").value ? "새 키 입력됨" : (keep && previous.key_saved ? "저장된 키 유지" : "저장된 키 없음");
  });
  $("ai-base-url").addEventListener("input", () => {
    cancelModelLookup();
    const profile = saved.profiles[provider()];
    $("ai-api-key").value = "";
    showModels([], $("ai-api-model").value);
    $("ai-key-status").textContent = profile.key_saved && $("ai-base-url").value.trim().replace(/\/$/, "") === profile.base_url ? "저장된 키 유지" : "저장된 키 없음";
  });
  $("ai-show-key").addEventListener("click", () => { const show = $("ai-api-key").type === "password"; $("ai-api-key").type = show ? "text" : "password"; $("ai-show-key").textContent = show ? "숨기기" : "보기"; $("ai-show-key").setAttribute("aria-pressed", String(show)); });
  $("ai-clear-key").addEventListener("click", () => { cancelModelLookup(); clearKey = true; dirty = true; $("ai-api-key").value = ""; $("ai-key-status").textContent = "설정 저장 시 키를 삭제합니다."; updateControls(); result(""); });
  $("test-ai-connection").addEventListener("click", async () => {
    const body = payload(); busy(true, "test"); result("선택한 실행 방식의 연결을 확인합니다…");
    try { const response = await api("/api/ai-connection/test", { method: "POST", body }); result(response.message, true); }
    catch (error) { result(error.message); }
    finally { busy(false); }
  });
  $("save-ai-connection").addEventListener("click", async () => {
    const body = payload(); busy(true, "save");
    try {
      if (!state.project?.read_only) await saveProject();
      const response = await api("/api/ai-connection", { method: "PUT", body });
      fill(response, mode === "api" ? models : []); state.aiConnection = response;
      if (state.status) state.status.ai_connection = response;
      result("설정을 저장했습니다. 다음 생성 요청부터 적용됩니다.", true);
      renderHardwareSupport(); render(); await refreshStatus();
    } catch (error) { result(error.message); }
    finally { busy(false); }
  });
  $("studio-add-device").addEventListener("click", () => { $("prompt").value = window.studioI18n.translate("연결할 부품과 GPIO를 알려줄게. "); $("prompt").focus(); });
  function render() {
    const connection = state.status?.ai_connection || state.aiConnection || saved;
    if (connection) $("studio-ai-mode").textContent = connection.mode === "api" ? "API · " + (connection.api_model || "설정 필요") : "로컬 모델";
    $("studio-board-name").textContent = state.board?.label || "확인 중";
    $("studio-port-name").textContent = $("port-select").value || "선택 안 함";
    const assignments = state.project?.assignments || [];
    $("studio-assignment-count").textContent = assignments.length + "개";
    $("studio-device-list").innerHTML = assignments.length ? assignments.map(item => `<div class="studio-device-row"><strong>${esc(item.name || "장치")}</strong><span>${esc(state.board?.pins?.find(p => p.number === Number(item.pin))?.label || `GPIO ${item.pin}`)}</span><small>${esc(item.function || "")}</small></div>`).join("") : '<p class="studio-empty-devices">아직 연결 정보를 등록하지 않았습니다.<br>예: “GPIO16에 LED를 연결했어”</p>';
    $("studio-framework").textContent = "Arduino";
    if ($("composer-model-label")) {
      $("composer-model-label").textContent = connection?.mode === "api" ? `API · ${connection.api_model || "설정 필요"}` : `로컬 · ${state.status?.models?.find(m => m.id === (state.project?.model === "auto" ? state.status?.hardware?.auto_model : state.project?.model))?.name || "모델 자동 선택"}`;
      $("composer-context-board").textContent = state.board?.label || "";
      $("composer-context-file").textContent = (state.project?.name || "sketch") + ".ino";
    }
    $("open-ai-connection").disabled = state.busy || pending;
    const native = state.project?.framework === "espidf";
    $("libraries-panel").querySelector(".note").textContent = native ? "ESP-IDF 컴포넌트 폴더 또는 ZIP을 추가하세요. 선택한 컴포넌트를 빌드에 포함합니다." : "Arduino 라이브러리 폴더 또는 ZIP을 가져오세요. 선택한 라이브러리의 헤더와 예제를 AI가 참고하고 빌드에 포함합니다.";
    if (!dialog.open && connection && !dirty) saved = connection;
  }
  $("port-select").addEventListener("change", render);
  return { open, render };
};
