"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const state = { project: null, board: null, libraries: [], status: null, ports: [], busy: false,
    workspace: null, entrypoint: "main/sketch.ino", files: new Map(), openPaths: [], activePath: null,
    collapsed: new Set(["libraries"]), pendingChat: null, lastMetrics: null,
    revisions: null, chat: [], metadataBaseline: null, fileLoadSequence: 0, fileLoading: false,
    codeIndex: null, generationMode: null, patch: null, chatHasMore: false, chatBefore: null, loadingOlderChat: false,
    hardwareCheck: "pending", hardwareError: "", hardwareNoticeShown: false, statusRequest: null, portExplicit: false };
  let saveTimer, toastTimer, modelLibrary, aiConnection, editorAssist;
  let saveChain = Promise.resolve();
  let saveSequence = 0;
  const disabledBeforeBusy = new Map();
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const finite = (value) => value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
  const seconds = (value) => finite(value) ? `${Number(value).toFixed(2)} 초` : "미측정";
  const bytes = (value) => finite(value) ? `${(Number(value) / 1024).toFixed(1)} KB` : "미측정";
  const internalFile = (path) => String(path).replaceAll("\\", "/").toLowerCase() === "board.json";
  const unnamedSketch = () => state.project?.untitled === true || !state.project?.name;
  const sketchNeedsSave = () => unnamedSketch() || state.project?.saved_workspace_revision !== state.project?.workspace_revision;
  const sketchTitle = () => state.project?.name || "sketch";
  const visibleFileName = path => path === state.entrypoint ? sketchTitle() + ".ino" : path.split("/").at(-1);

  function fileIcon(filePath) {
    if (/\.ino$/i.test(filePath)) return ["ino", "ino"];
    if (/\.h(pp)?$/i.test(filePath)) return ["h", "header"];
    if (/\.json$/i.test(filePath)) return ["{}", "json"];
    if (/\.(md|txt)$/i.test(filePath)) return ["≡", "doc"];
    return ["C", ""];
  }
  function renderFileTree() {
    if (!state.workspace) return;
    const render = (nodes, depth = 0) => nodes.filter((node) => !internalFile(node.path)).map((node) => {
      if (node.kind === "directory") {
        const folded = state.collapsed.has(node.path);
        return `<button class="file-row folder" type="button" data-folder="${esc(node.path)}" data-depth="${depth}" aria-expanded="${!folded}"><span class="file-chevron">${folded ? "▶" : "▼"}</span><span class="file-name"${node.path === "main" ? "" : ' translate="no"'}>${esc(node.path === "main" ? "스케치" : node.name)}</span></button>${folded ? "" : render(node.children || [], depth + 1)}`;
      }
      const [icon, type] = fileIcon(node.path);
      return `<button type="button" class="file-row${node.path === state.activePath ? " active" : ""}" data-file="${esc(node.path)}" data-depth="${depth}" title="${esc(node.path)}"><span class="file-chevron"></span><span class="file-type-icon ${type}">${icon}</span><span class="file-name" translate="no">${esc(node.name)}</span>${state.files.get(node.path)?.dirty ? '<span class="file-dirty">•</span>' : node.read_only ? '<span class="readonly-mark">읽기</span>' : ""}</button>`;
    }).join("");
    $("file-tree").innerHTML = render(state.workspace.tree || []);
    $("file-tree").querySelectorAll("[data-depth]").forEach((row) => { row.style.paddingLeft = `${8 + Number(row.dataset.depth) * 13}px`; });
    $("file-tree").querySelectorAll("[data-folder]").forEach((row) => row.addEventListener("click", () => {
      state.collapsed.has(row.dataset.folder) ? state.collapsed.delete(row.dataset.folder) : state.collapsed.add(row.dataset.folder);
      renderFileTree();
    }));
    $("file-tree").querySelectorAll("[data-file]").forEach((row) => row.addEventListener("click", () => openFile(row.dataset.file).catch(showError)));
  }
  function renderFileTabs() {
    $("editor-tabs").innerHTML = state.openPaths.filter((path) => !internalFile(path)).map((filePath) => {
      const file = state.files.get(filePath); const [icon, type] = fileIcon(filePath);
      return `<div class="editor-tab${filePath === state.activePath ? " active" : ""}" role="tab" tabindex="0" aria-selected="${filePath === state.activePath}" data-tab="${esc(filePath)}" title="${esc(filePath === state.entrypoint ? sketchTitle() + '.ino' : filePath)}"><span class="file-type-icon ${type}">${icon}</span><span class="editor-tab-name">${esc(visibleFileName(filePath))}</span>${file?.dirty || (filePath === state.entrypoint && sketchNeedsSave()) ? '<span class="dirty-mark" aria-label="저장하지 않음">•</span>' : ""}<button class="editor-tab-close" data-close="${esc(filePath)}" type="button" aria-label="${esc(visibleFileName(filePath))} 탭 닫기">×</button></div>`;
    }).join("");
    $("editor-tabs").querySelectorAll("[data-tab]").forEach((tab) => {
      const activate = () => openFile(tab.dataset.tab).catch(showError);
      tab.addEventListener("click", (event) => { if (!event.target.closest("[data-close]")) activate(); });
      tab.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activate(); } });
    });
    $("editor-tabs").querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => closeFile(button.dataset.close)));
  }
  function captureDraft() {
    const file = state.files.get(state.activePath);
    if (!file || file.read_only || state.busy || projectReadOnly()) return;
    file.draft = $("code-editor").value;
    file.dirty = file.draft !== file.content;
    renderFileTabs(); renderFileTree();
    $("save-state").textContent = unnamedSketch() ? "저장 전 · 임시 보관" : [...state.files.values()].some((entry) => entry.dirty) ? "저장하지 않은 변경" : "이 PC에 작업 보관됨";
    renderRevisionSummary();
  }
  async function refreshWorkspace() {
    state.workspace = await api("/api/workspace");
    state.entrypoint = state.workspace.entrypoint || state.project?.entrypoint || "main/sketch.ino";
    const root = (state.workspace.tree || []).find(node => node.path === "main");
    for (const node of root?.children || []) {
      if (node.kind !== "directory" && /\.(ino|h|hpp|c|cpp)$/i.test(node.path) && !state.openPaths.includes(node.path)) state.openPaths.push(node.path);
    }
    renderFileTree();
    renderFileTabs();
  }
  async function openFile(filePath, force = false) {
    if (internalFile(filePath)) return;
    if (state.busy && state.generationMode !== "patch" && filePath !== state.entrypoint) return toast(`작업 중에는 ${state.entrypoint}를 표시합니다.`);
    if (state.busy && filePath === state.entrypoint && state.activePath === state.entrypoint && !force) return;
    captureDraft();
    const sequence = ++state.fileLoadSequence;
    let file = state.files.get(filePath);
    if (!file || (force && !file.dirty)) {
      state.fileLoading = true; $("code-editor").readOnly = true; $("save-code").disabled = true;
      $("stream-state").textContent = "파일을 불러오는 중…";
      try { file = await api(`/api/files?path=${encodeURIComponent(filePath)}`); }
      catch (error) {
        if (sequence === state.fileLoadSequence) {
          state.fileLoading = false;
          $("code-editor").readOnly = state.busy || projectReadOnly() || Boolean(state.files.get(state.activePath)?.read_only);
          $("save-code").disabled = state.busy || projectReadOnly() || Boolean(state.files.get(state.activePath)?.read_only);
          $("stream-state").textContent = "파일을 불러오지 못했습니다.";
        }
        throw error;
      }
      if (sequence !== state.fileLoadSequence) return;
      if (file.binary) throw new Error("텍스트 소스 파일만 편집할 수 있습니다.");
      file.draft = file.content; file.dirty = false;
      state.files.set(filePath, file);
    }
    state.fileLoading = false;
    if (!state.openPaths.includes(filePath)) state.openPaths.push(filePath);
    state.activePath = filePath;
    editorAssist?.close();
    $("code-editor").value = file.draft;
    $("code-editor").readOnly = state.busy || projectReadOnly() || Boolean(file.read_only);
    $("code-editor").scrollTop = 0; $("code-editor").scrollLeft = 0;
    $("active-file-path").textContent = filePath.replace(/^main\//, "스케치/").replaceAll("/", " / ");
    $("file-readonly").hidden = !file.read_only && !projectReadOnly();
    $("save-code").disabled = state.busy || projectReadOnly() || Boolean(file.read_only);
    $("editor-language").textContent = "";
    $("stream-state").textContent = file.read_only || projectReadOnly() ? "읽기 전용" : "편집 가능";
    renderFileTabs(); renderFileTree(); updateEditorLines();
    renderScope();
  }
  function closeFile(filePath) {
    if (state.busy) return;
    const file = state.files.get(filePath);
    if (file?.dirty && !window.confirm(window.studioI18n.translate(`${filePath}의 저장하지 않은 변경을 버리고 닫을까요?`))) return;
    state.openPaths = state.openPaths.filter((path) => path !== filePath);
    state.files.delete(filePath);
    if (state.activePath === filePath) { state.activePath = null; openFile(state.openPaths.at(-1) || state.entrypoint).catch(showError); }
    else { renderFileTabs(); renderFileTree(); }
  }
  async function saveOpenFiles() {
    if (projectReadOnly()) return;
    if (!state.busy) captureDraft();
    for (const [filePath, file] of state.files) {
      if (!file.dirty || file.read_only) continue;
      const draft = file.draft;
      const saved = await api("/api/files", { method: "PUT", body: { path: filePath, content: draft, expected_sha256: file.sha256 } });
      const currentDraft = file.draft;
      Object.assign(file, saved, { draft: currentDraft, dirty: currentDraft !== saved.content });
      if (filePath === state.entrypoint) state.project.code = saved.content;
    }
    renderFileTabs(); renderFileTree();
  }
  async function saveAll(saveAs = false, exportFile = true) {
    if (state.busy) return;
    captureDraft(); clearTimeout(saveTimer); setBusy(true, "project-save");
    $("file-menu").open = false;
    try {
      await saveChain; await saveOpenFiles(); await saveProject(); await refreshRevisions();
      await api("/api/project/save", { method: "POST", body: {
        expected_workspace_revision: state.revisions.workspace_revision,
        comment_language: commentLanguage(), show_changes: $("show-changes").checked
      }});
      await refreshRevisions(); await refreshCodeIndex();
      if (!exportFile) return;
      if (window.pywebview?.api?.save_project_file) {
        const result = await window.pywebview.api.save_project_file(saveAs);
        if (result.error) throw new Error(result.error);
        toast(result.cancelled ? "파일 저장을 취소했습니다. 이 PC의 작업과 기록은 보관했습니다." : `프로젝트 저장 완료 · ${result.path}`);
      } else {
        const response = await fetch("/api/project/archive");
        if (!response.ok) throw new Error("프로젝트 파일을 만들지 못했습니다.");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = `${state.project.name || "SingSingAI Studio"}.hwstudio`; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        toast("코드·대화·버전이 담긴 프로젝트 파일을 저장했습니다.");
      }
    } finally { setBusy(false); }
  }
  async function openProjectDocument(file = null) {
    if (state.busy) return;
    await saveAll(false, false);
    $("file-menu").open = false;
    if (!file && !window.pywebview?.api?.open_project_file) { $("project-file-input").click(); return; }
    setBusy(true, "project-open");
    try {
      let result;
      if (file) {
        if (file.size > 128 * 1024 * 1024) throw new Error("프로젝트 파일은 128MB 이하만 열 수 있습니다.");
        const response = await fetch("/api/project/open", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
        result = await response.json(); if (!response.ok) throw new Error(result.detail || "프로젝트를 열지 못했습니다.");
      } else result = await window.pywebview.api.open_project_file();
      if (result.error) throw new Error(result.error);
      if (result.opened) location.reload();
    } finally { setBusy(false); $("project-file-input").value = ""; }
  }

  async function exportSketch() {
    if (state.busy || projectReadOnly()) return;
    await saveAll(false, false);
    setBusy(true, "sketch-export"); closeMenus();
    try {
      if (window.pywebview?.api?.export_sketch_folder) {
        const result = await window.pywebview.api.export_sketch_folder();
        if (result.error) throw new Error(result.error);
        if (result.saved) toast(`Arduino 스케치 저장 완료 · ${result.path}`);
      } else {
        const response = await fetch("/api/project/sketch.zip");
        if (!response.ok) throw new Error("Arduino 스케치를 내보내지 못했습니다.");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = "Arduino-sketch.zip"; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        toast(".ino 코드가 들어 있는 스케치 폴더를 내보냈습니다. 대화·버전은 프로젝트 저장으로 보관하세요.");
      }
    } catch(error) { showError(error); }
    finally { setBusy(false); }
  }
  async function saveCurrentSketch(saveAs = false) {
    if (state.busy || projectReadOnly()) return false;
    await saveAll(false, false); closeMenus(); setBusy(true, "sketch-save");
    try {
      if (window.pywebview?.api?.save_sketch_file) {
        const result = await window.pywebview.api.save_sketch_file(saveAs);
        if (result.error) throw new Error(result.error);
        if (!result.saved) { toast("저장을 취소했습니다. 작성 중인 스케치는 임시 보관됩니다."); return false; }
        state.project = result.project;
        toast(`스케치 저장 완료 · ${result.path}`);
      } else {
        const name = await window.requestSketchName(sketchTitle());
        if (!name) return false;
        const identity = await api("/api/project/document");
        const response = await fetch(`/api/project/sketch.zip?name=${encodeURIComponent(name)}&profile=${encodeURIComponent(identity.profile)}`);
        if (!response.ok) throw new Error("스케치를 저장하지 못했습니다.");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = `${name}.zip`; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        state.project = await api("/api/project/name", {method:"POST",body:{name,profile:identity.profile,saved_workspace_revision:identity.workspace_revision}});
        toast("Arduino 스케치 폴더를 ZIP으로 다운로드했습니다.");
      }
      renderFrameworkLabel(); renderFileTabs(); $("save-state").textContent = "스케치 저장됨"; await refreshRevisions();
      return true;
    } catch (error) { showError(error); return false; }
    finally { setBusy(false); }
  }
  async function openSketch(file = null) {
    if (state.busy) return;
    await saveAll(false, false); closeMenus();
    if (!file && !window.pywebview?.api?.open_sketch_file) { $("sketch-file-input").click(); return; }
    setBusy(true, "sketch-open");
    try {
      let result;
      if (file) {
        if (file.size > 256 * 1024) throw new Error("스케치 파일은 256KB 이하만 열 수 있습니다.");
        result = await api("/api/project/sketch/open", {method:"POST",body:{name:file.name.replace(/\.ino$/i,""),entrypoint:file.name,files:{[file.name]:await file.text()},expected_workspace_revision:state.revisions.workspace_revision}});
      } else result = await window.pywebview.api.open_sketch_file(state.revisions.workspace_revision);
      if (result.error) throw new Error(result.error);
      if (result.opened) await activateOpenedProject(result);
    } catch(error) { showError(error); }
    finally { setBusy(false); $("sketch-file-input").value = ""; }
  }

  let changeTimer, changeSequence = 0, currentChanges = null;
  function scheduleChanges() {
    clearTimeout(changeTimer); changeSequence++;
    $("change-legend").hidden = !$("show-changes").checked;
    if (!$("show-changes").checked) { $("change-lines").replaceChildren(); return; }
    changeTimer = setTimeout(() => refreshChanges().catch(() => { $("change-counts").textContent = "변경 비교를 불러오지 못했습니다."; }), 180);
  }
  async function refreshChanges() {
    if (!state.activePath || !$("show-changes").checked) return;
    const sequence = ++changeSequence, path = state.activePath, content = $("code-editor").value;
    const result = await api("/api/project/changes", { method: "POST", body: { path, content } });
    if (sequence !== changeSequence || path !== state.activePath || content !== $("code-editor").value || !$("show-changes").checked) return;
    currentChanges = result;
    const mapped = new Map();
    for (const item of result.lines || []) { const list = mapped.get(item.line) || []; list.push(item.kind); mapped.set(item.line, list); }
    $("change-lines").innerHTML = content.split("\n").map((_, i) => `<span class="change-line ${(mapped.get(i+1) || []).map(k => `line-${k}`).join(" ")}"> </span>`).join("");
    const counts = result.counts || { added: 0, modified: 0, deleted: 0 };
    $("change-counts").textContent = `${result.label || "이전 버전과 비교"} · 추가 ${counts.added} · 수정 ${counts.modified} · 삭제 ${counts.deleted}`;
    syncEditorScroll();
    return result;
  }
  async function showCurrentDiff() {
    if (state.busy) return;
    if (!$("show-changes").checked) { $("show-changes").checked = true; $("change-legend").hidden = false; }
    await refreshChanges();
    if (!currentChanges || currentChanges.path !== state.activePath) return;
    state.patch = { raw: "", mode: "comparison", diffs: [currentChanges] };
    $("patch-title").textContent = "프로젝트 변경사항"; $("patch-state").textContent = currentChanges.label;
    $("patch-checks").replaceChildren(); $("diff-file").innerHTML = `<option value="${esc(currentChanges.path)}">${esc(currentChanges.path)}</option>`;
    $("patch-diff-tab").disabled = false; showPatchView("diff"); showPatchPanel(true);
  }
  async function syncMainFile(code) {
    state.project = await api("/api/project"); state.metadataBaseline = metadataSnapshot();
    const file = await api(`/api/files?path=${encodeURIComponent(state.entrypoint)}`);
    state.files.set(state.entrypoint, { ...file, draft: file.content, dirty: false });
    if (state.activePath === state.entrypoint) { $("code-editor").value = file.content; updateEditorLines(); }
    renderFileTabs(); await refreshWorkspace();
  }
  function highlightCode() {
    const source = $("code-editor").value;
    const plain = !/\.(ino|cpp|c|h|hpp|json)$/i.test(state.activePath || state.entrypoint);
    if (plain) $("syntax-code").textContent = source + "\n";
    else $("syntax-code").innerHTML = window.ArduinoEditor.highlight(source);
    syncEditorScroll();
  }
  function syncEditorScroll() {
    $("line-numbers").scrollTop = $("code-editor").scrollTop;
    $("syntax-code").style.transform = `translate(${-$("code-editor").scrollLeft}px, ${-$("code-editor").scrollTop}px)`;
    $("change-lines").style.transform = `translateY(${-$("code-editor").scrollTop}px)`;
  }
  async function refreshCodeIndex() {
    state.codeIndex = await api("/api/code-index"); renderScope(); renderProjectMemory();
  }
  function renderScope() {
    if (!$("edit-scope")) return;
    const mode = $("edit-scope").value;
    const file = state.codeIndex?.files?.find((entry) => entry.path === state.activePath);
    const editable = Boolean(file && !projectReadOnly() && !state.files.get(state.activePath)?.read_only);
    for (const value of ["file", "symbol"]) $("edit-scope").querySelector(`option[value="${value}"]`).disabled = !editable;
    const previous = $("symbol-select").value;
    const symbols = (file?.symbols || []).filter((symbol) => symbol.editable !== false && ["function", "method", "function_definition"].includes(symbol.kind));
    $("symbol-select").innerHTML = `<option value="">${symbols.length ? "수정할 함수를 선택하세요" : "이 파일에는 선택할 함수가 없습니다"}</option>` + symbols.map((symbol) => `<option value="${esc(symbol.id)}">${esc(symbol.qualified_name || symbol.name || symbol.signature)} · ${symbol.start_line}–${symbol.end_line}줄</option>`).join("");
    if ([...$("symbol-select").options].some((option) => option.value === previous)) $("symbol-select").value = previous;
    $("symbol-select").hidden = mode !== "symbol";
    $("scope-target").textContent = mode === "auto" ? "필요한 파일과 함수를 찾습니다." : mode === "whole" ? `${state.entrypoint} 전체를 다시 작성합니다.` : editable ? state.activePath : "수정할 소스 파일을 먼저 선택하세요.";
    $("scope-target").classList.toggle("patch-whole-notice", mode === "whole");
  }
  function renderProjectMemory(extra = {}) {
    const memory = { ...(state.codeIndex?.memory || {}), ...extra };
    if (finite(extra.retrieved_history_records)) state.lastRetrievedHistory = extra.retrieved_history_records;
    const fields = [];
    if (state.codeIndex?.files) fields.push(`프로젝트 파일 ${state.codeIndex.files.length}개`);
    if (finite(memory.project_bytes)) fields.push(`프로젝트 크기 ${bytes(memory.project_bytes)}`);
    if (finite(memory.index_cache_bytes)) fields.push(`검색 인덱스 캐시(추정) ${bytes(memory.index_cache_bytes)}`);
    if (finite(memory.ram_process_mib)) fields.push(`프로젝트 서버 RAM ${Number(memory.ram_process_mib).toFixed(1)} MiB · 모델 프로세스 제외`);
    if (finite(memory.history_records)) fields.push(`보관한 대화 기록 ${Number(memory.history_records).toLocaleString()}개`);
    if (finite(state.lastRetrievedHistory)) fields.push(`최근 요청에 참고한 기록 ${state.lastRetrievedHistory}개`);
    if (finite(memory.context_tokens)) fields.push(`모델 문맥 한도 ${Number(memory.context_tokens).toLocaleString()}토큰`);
    $("project-memory-stats").textContent = fields.length ? fields.join("\n") : "아직 프로젝트 정보를 확인하지 못했습니다.";
  }
  function selectedScope() {
    const selection = $("edit-scope").value;
    if (selection === "auto" || selection === "whole") return undefined;
    if (!state.activePath?.startsWith("main/") || state.files.get(state.activePath)?.read_only) throw new Error("왼쪽에서 수정할 소스 파일을 먼저 선택하세요.");
    const scope = { file: state.activePath };
    if (selection === "symbol") {
      if (!$("symbol-select").value) throw new Error("수정할 함수를 선택하세요.");
      scope.symbol = $("symbol-select").value;
    }
    return scope;
  }
  function planNode(plan) {
    const node = document.createElement("section"); node.className = "edit-plan";
    const heading = document.createElement("h4"); heading.textContent = "수정할 부분"; node.append(heading);
    if (plan.summary) { const summary = document.createElement("p"); summary.textContent = plan.summary; node.append(summary); }
    const list = document.createElement("ul"); list.className = "edit-plan-files";
    for (const entry of plan.files || []) {
      const item = document.createElement("li"); const title = document.createElement("strong"); title.textContent = entry.path || entry; item.append(title);
      if (entry.symbols?.length) { const symbols = document.createElement("span"); symbols.textContent = entry.symbols.map((symbol) => typeof symbol === "string" ? symbol : symbol.name || symbol.id).join(", "); item.append(symbols); }
      list.append(item);
    }
    node.append(list); return node;
  }
  function receivePlan(plan) {
    state.patch ||= { raw: "", diffs: [], mode: "patch" }; state.patch.plan = plan;
    state.pendingChat?.querySelector(".edit-plan")?.remove();
    state.pendingChat?.append(planNode(plan));
    if (plan.new_files?.length) state.pendingChat?.append(summaryText("p", "edit-preservation", `새 파일: ${plan.new_files.join(" · ")} · 검사 후 함께 저장`));
    for (const change of plan.assignment_changes || []) state.pendingChat?.append(summaryText("p", "edit-preservation", `${change.name || change.id} 핀 설정: ${change.before == null ? "새 연결" : `GPIO ${change.before}`} → GPIO ${change.after} · 검사 후 코드와 함께 저장`));
    if (plan.memory) renderProjectMemory(plan.memory);
    $("patch-state").textContent = "수정 범위 확인 · 초안 작성 중";
    $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
  }
  function recoveryNode(recovery, diagnostic, canResume = true) {
    const card = document.createElement("section"); card.className = "edit-plan agent-recovery";
    const labels = { pending: "대기", working: "처리 중", verified: "컴파일·설정된 검사 통과", failed: "추가 확인 필요" };
    card.append(summaryText("h4", "", recovery.state === "completed" ? (recovery.mode === "planned" ? "단계별 생성 완료" : "단계별 복구 완료") : recovery.state === "needs_input" ? "대화로 이어서 진행" : "작업을 나누어 처리 중"));
    const list = document.createElement("ol");
    for (const step of recovery.steps || []) list.append(summaryText("li", "", `${step.label} · ${step.status === "verified" && step.function_tests === "not_configured" ? "컴파일 통과 · 동작검사 미설정" : labels[step.status] || "대기"}${step.reused ? " · 보관한 단계 재사용" : ""}`));
    card.append(list, summaryText("p", "supporting", recovery.state === "completed" ? "전체 검사 후 파일을 함께 저장했습니다. 버전 기록에서 되돌릴 수 있습니다." : "임시 작업본에서 검사합니다. 전체가 통과하기 전에는 현재 프로젝트를 변경하지 않습니다."));
    if (recovery.checkpoint && recovery.state !== "completed") card.append(summaryText("p", "supporting", `검사를 통과한 ${recovery.completed_steps || 0}개 단계를 이 PC에 보관했습니다. 같은 요청을 이어가면 재검사 후 남은 단계부터 진행합니다. 코드나 조건을 바꾸면 새로 계획합니다.`));
    if (recovery.state === "needs_input" && canResume) {
      const button = document.createElement("button"); button.type = "button"; button.className = "small-button";
      button.textContent = recovery.checkpoint ? "남은 단계 이어서 진행" : "설명을 추가해 이어서 진행";
      button.addEventListener("click", () => { if (state.busy) return; $("prompt").value = window.studioI18n.translate("이어서 진행해줘. "); $("prompt").focus(); });
      card.append(button);
    }
    if (diagnostic) { const details = document.createElement("details"); details.append(summaryText("summary", "", "확인하지 못한 내용"), summaryText("pre", "", diagnostic)); card.append(details); }
    return card;
  }
  function showPatchPanel(open) {
    const panel = $("patch-panel");
    if (!open) {
      const details = panel.closest(".chat-patch-preview");
      const comparison = panel.closest(".chat-comparison");
      $("patch-parking").append(panel);
      details?.remove(); comparison?.remove();
    } else {
      showHistory(false);
      const owner = state.patch?.mode === "patch" && state.pendingChat?.isConnected ? state.pendingChat : null;
      let details = panel.closest(".chat-patch-preview");
      if (!details || (owner && !owner.contains(panel)) || (!owner && !panel.closest(".chat-comparison"))) {
        showPatchPanel(false);
        let host = owner;
        if (!host) {
          host = document.createElement("article"); host.className = "chat-message assistant chat-comparison";
          host.append(summaryText("div", "chat-message-header", "코드 비교"));
          $("chat-messages").append(host);
        }
        details = document.createElement("details"); details.className = "chat-patch-preview";
        details.append(summaryText("summary", "", owner ? "작성 중인 코드·변경 비교" : "비교 내용"), panel);
        host.append(details);
      }
      details.open = true;
      panel.hidden = false;
      details.scrollIntoView({block:"nearest"});
    }
    panel.hidden = !open;
    $("change-view-toggle").setAttribute("aria-expanded", String(open));
  }
  function showPatchView(view) {
    const diff = view === "diff" && Boolean(state.patch?.diffs?.length);
    $("patch-draft").hidden = diff; $("patch-diff").hidden = !diff;
    $("patch-draft-tab").classList.toggle("active", !diff); $("patch-diff-tab").classList.toggle("active", diff);
    $("diff-file").hidden = !diff;
    if (diff) renderDiff();
  }
  function beginPatch() {
    state.pendingChat?.querySelector(".pending-result-details")?.remove();
    state.patch = { raw: "", diffs: [], mode: "patch", result: null };
    $("patch-title").textContent = "수정 초안"; $("patch-state").textContent = "수정 범위를 확인하고 있습니다.";
    $("patch-draft").textContent = "수정할 부분을 찾은 뒤 작성한 코드를 여기에 표시합니다.";
    $("patch-diff").textContent = ""; $("patch-checks").replaceChildren(); $("patch-diff-tab").disabled = true;
    showPatchView("draft"); showPatchPanel(true);
  }
  function readablePatchFragments(raw) {
    const fragments = [];
    const fields = /(?<!\\)"(?:replacement|code)"\s*:\s*"/g;
    for (const match of raw.matchAll(fields)) {
      let text = "";
      for (let index = match.index + match[0].length; index < raw.length; index++) {
        const char = raw[index]; if (char === '"') break;
        if (char !== "\\") { text += char; continue; }
        const escaped = raw[++index]; if (escaped === undefined) break;
        if (escaped === "u") { const hex = raw.slice(index + 1, index + 5); if (!/^[a-fA-F0-9]{4}$/.test(hex)) break; text += String.fromCharCode(parseInt(hex, 16)); index += 4; }
        else text += ({ '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" })[escaped] ?? escaped;
      }
      fragments.push(text);
    }
    return fragments;
  }
  function appendPatchToken(text) {
    state.patch.raw += text || "";
    const fragments = readablePatchFragments(state.patch.raw);
    $("patch-draft").textContent = fragments.some(Boolean) ? fragments.join("\n\n") : "수정 초안을 수신하고 있습니다. 코드가 도착하면 여기에 표시합니다.";
    $("patch-state").textContent = `${state.patch.raw.length.toLocaleString()}자 수신 · 아직 적용하지 않음`;
    if ($("follow-stream").checked) $("patch-draft").scrollTop = $("patch-draft").scrollHeight;
  }
  function normalizeDiffs(value) {
    if (Array.isArray(value)) return value.map((entry) => typeof entry === "string" ? { path: "변경 내용", diff: entry } : entry);
    return value && typeof value === "object" ? Object.entries(value).map(([path, diff]) => ({ path, diff })) : [];
  }
  function renderDiff() {
    const entry = state.patch?.diffs?.find((item) => item.path === $("diff-file").value) || state.patch?.diffs?.[0];
    const diff = entry?.diff || "";
    $("patch-diff").innerHTML = diff.split("\n").map((line) => `<span class="${line.startsWith("+") && !line.startsWith("+++") ? "diff-add" : line.startsWith("-") && !line.startsWith("---") ? "diff-remove" : line.startsWith("@@") || line.startsWith("---") || line.startsWith("+++") ? "diff-hunk" : ""}">${esc(line)}\n</span>`).join("");
  }
  function functionTestSummary(tests) {
    if (!tests) return { text: "함수 테스트: 확인 결과 없음", success: null };
    if (tests?.status === "not_configured") return { text: "함수 테스트: 미설정 · 동작 미검증", success: null };
    if (tests?.status === "unavailable") return { text: "함수 테스트: 실행 불가 · 동작 미검증", success: null };
    if (tests.tested === false || tests.executed === false || ["skipped", "not_run"].includes(tests.status)) return { text: "함수 테스트: 실행 안 함", success: null };
    const total = tests.total ?? (Array.isArray(tests.tests) ? tests.tests.length : null);
    if (tests.passed === true || tests.success === true || tests.status === "passed") return { text: `지정한 함수 테스트: 통과${finite(total) ? ` (${total}개)` : ""}`, success: true };
    if (tests.passed === false || tests.success === false || tests.status === "failed") return { text: "지정한 함수 테스트: 실패", success: false };
    return { text: "함수 테스트: 결과 확인 불가", success: null };
  }
  function preservationText(value) {
    if (value?.verified !== true) return "원문 보존: 아직 확인되지 않았습니다.";
    const files = Array.isArray(value.unchanged_files) ? value.unchanged_files.length : value.unchanged_files;
    if (String(value.scope || "").startsWith("each_staged_AST_transaction_verified")) return `원문 보존: 각 단계의 수정 범위 밖 코드 일치 · 미변경 파일 ${finite(files) ? files : 0}개 전체 동일`;
    const parts = []; if (finite(files)) parts.push(`미변경 파일 ${files}개 전체 동일`); if (finite(value.unchanged_bytes)) parts.push(`수정 구간 밖 ${Number(value.unchanged_bytes).toLocaleString()}바이트 일치`);
    return parts.length ? `원문 보존: ${parts.join(" · ")}` : "원문 보존: 서버가 보고한 보존 검사를 통과했습니다.";
  }
  function verificationNode(result) {
    const node = document.createElement("div"); node.className = "edit-verification";
    const compile = document.createElement("span"); compile.textContent = result.build ? `컴파일: ${result.build.success ? "통과" : "실패"}` : "컴파일: 확인 결과 없음";
    compile.className = result.build ? result.build.success ? "check-pass" : "check-failed" : ""; node.append(compile);
    const test = functionTestSummary(result.function_tests); const functions = document.createElement("span"); functions.textContent = test.text;
    functions.className = test.success === true ? "check-pass" : test.success === false ? "check-failed" : ""; node.append(functions);
    const behavior = result.validation?.behavior;
    if (behavior) {
      for (const check of behavior.checks || []) {
        node.append(summaryText("span", check.passed ? "check-pass" : "check-failed",
          `가상 보드 ${check.passed ? "통과" : "실패"} · ${check.message}`));
      }
      if (behavior.message) node.append(summaryText("span", "summary-warning", behavior.message));
    }
    for (const check of (result.validation?.requirements || result.change_summary?.requirements)?.checks || []) {
      const requirement = document.createElement("span"); requirement.className = check.passed ? "check-pass" : "check-failed";
      requirement.textContent = `요청 확인: ${check.message}`; node.append(requirement);
    }
    if (result.preservation?.function_bodies_preserved) node.append(summaryText("span", "check-pass", "기존 함수 본문: 그대로 이동 확인"));
    for (const change of result.change_summary?.assignment_changes || []) {
      const assignment = document.createElement("span"); assignment.textContent = `${change.name || change.id}: ${change.before == null ? "새 연결" : `GPIO ${change.before}`} → GPIO ${change.after}${result.saved ? " · 설정 저장됨" : " · 설정 변경 후보"}`; node.append(assignment);
    }
    return node;
  }
  function uploadResultText(upload, saved) {
    if (!upload) return "";
    const port = upload.port ? `${upload.port} · ` : "";
    if (upload.status === "uploaded") return `${port}업로드 완료`;
    if (upload.status === "failed") return `${port}업로드 실패${saved ? " · 코드는 저장됨" : ""}`;
    if (upload.status === "skipped") return `${port}업로드하지 않음${saved ? " · 코드는 저장됨" : ""}`;
    if (["not_requested", "manual"].includes(upload.status)) return "수동 모드 · 자동 업로드하지 않음";
    return "업로드 결과 확인 필요";
  }
  function uploadResultNode(upload, saved) {
    const node = document.createElement("section"); node.className = "upload-result"; node.dataset.uploadStatus = upload.status || "unknown";
    node.append(summaryText("h4", "", "보드 업로드"));
    node.append(summaryText("p", "upload-result-state", uploadResultText(upload, saved)));
    if (upload.message) node.append(summaryText("p", "upload-result-message", upload.message));
    if (upload.stdout || upload.stderr) {
      const details = document.createElement("details"); details.className = "edit-diff-details"; details.append(summaryText("summary", "", "업로드 로그"));
      details.append(summaryText("pre", "edit-diff-preview", [upload.stdout, upload.stderr].filter(Boolean).join("\n"))); node.append(details);
    }
    return node;
  }
  function summaryText(tag, className, text) {
    const node = document.createElement(tag); node.className = className; node.textContent = text ?? ""; return node;
  }
  function summaryApplication(result, phase) {
    if (result.saved === true && result.change_summary?.applied === true) return "applied";
    return phase === "final" || result.change_summary?.status === "not_applied" ? "not_applied" : "proposed";
  }
  function summaryEvidence(change) {
    const details = document.createElement("details"); details.className = "summary-code-evidence";
    details.append(summaryText("summary", "", "코드 근거 보기"));
    const comparison = document.createElement("div"); comparison.className = "summary-code-comparison";
    for (const [key, label] of [["before_snippet", "변경 전"], ["after_snippet", "변경 후 후보"]]) {
      const side = document.createElement("div"); side.append(summaryText("span", "summary-code-label", label));
      side.append(summaryText("pre", "summary-snippet", change[key] || (key === "before_snippet" ? "이전 정의 없음" : "이후 정의 없음")));
      comparison.append(side);
    }
    details.append(comparison); return details;
  }
  function changeSummaryNode(result, phase) {
    const summary = result.change_summary;
    const application = summaryApplication(result, phase);
    const applied = application === "applied";
    const node = document.createElement("section"); node.className = "change-summary edit-result"; node.dataset.application = application;
    const header = document.createElement("div"); header.className = "change-summary-heading";
    header.append(summaryText("strong", "change-application", applied ? "변경 저장됨" : application === "proposed" ? "수정 후보 · 검사 중" : "적용하지 않음 · 원본 유지"));
    header.append(summaryText("span", "change-basis", "실제 코드 비교")); node.append(header);
    const request = document.createElement("section"); request.className = "change-summary-section change-request";
    request.append(summaryText("h4", "", "요청한 내용"));
    const requestText = summaryText("p", "change-request-text", summary.request || "이 기록에는 요청 원문이 없습니다.");
    if (summary.request) requestText.translate = false;
    request.append(requestText);
    if (summary.request_truncated) request.append(summaryText("span", "summary-note", "요청 원문의 일부입니다."));
    node.append(request);
    const changes = document.createElement("section"); changes.className = "change-summary-section change-facts";
    changes.append(summaryText("h4", "", applied ? "바뀐 내용" : "변경 후보 · 아직 적용하지 않음"));
    if (result.preservation?.function_bodies_preserved) {
      const moved = result.plan?.moved_functions?.join(", ");
      const destination = result.plan?.new_files?.find((path) => path.endsWith(".c"));
      changes.append(summaryText("p", "change-move", moved && destination ? `함수 이동: ${moved} → ${destination}` : "기존 함수 본문을 그대로 별도 파일로 이동했습니다."));
      changes.append(summaryText("p", "summary-note", "아래 추가·삭제 수치는 파일별 비교입니다. 이동한 함수 본문은 원본과 같습니다."));
    }
    const counts = document.createElement("div"); counts.className = "change-counts";
    for (const [key, label] of [["files", "파일"], ["functions", "함수"]]) {
      const group = document.createElement("div"); group.className = "change-count-group";
      group.append(summaryText("strong", "", label));
      for (const [action, name] of [["added", "추가"], ["modified", "수정"], ["deleted", "삭제"]]) {
        const value = summary.counts?.[key]?.[action];
        const count = summaryText("span", `change-count ${action}`, `${name} ${finite(value) ? Number(value).toLocaleString() : "확인 안 됨"}${finite(value) ? "개" : ""}`);
        count.dataset.count = `${key}-${action}`; group.append(count);
      }
      counts.append(group);
    }
    changes.append(counts);
    const lineCounts = summary.counts?.lines;
    if (lineCounts) changes.append(summaryText("p", "change-lines", `코드 줄 추가 ${Number(lineCounts.added || 0).toLocaleString()} · 삭제 ${Number(lineCounts.removed || 0).toLocaleString()} — 함수 정의 삭제와 별도 집계`));
    if (!summary.analysis_complete) changes.append(summaryText("p", "summary-note", "함수 집계는 분석 가능한 범위의 결과입니다. 분석하지 못한 내용은 아래 코드 비교에서 확인하세요."));
    if (summary.changed === false) changes.append(summaryText("p", "summary-note", "비교한 원문에서 변경을 찾지 못했습니다."));
    const facts = [...new Set((summary.facts || []).map(String))];
    if (facts.length) {
      const list = document.createElement("ul"); list.className = "change-key-facts";
      for (const fact of facts.slice(0, 4)) list.append(summaryText("li", "", fact)); changes.append(list);
      if (facts.length > 4) { const more = document.createElement("details"); more.className = "summary-more"; more.append(summaryText("summary", "", `코드에서 확인한 변화 ${facts.length - 4}개 더 보기`)); const rest = document.createElement("ul"); for (const fact of facts.slice(4)) rest.append(summaryText("li", "", fact)); more.append(rest); changes.append(more); }
    }
    const diffs = normalizeDiffs(result.diffs);
    for (const file of summary.files || []) {
      const row = document.createElement("section"); row.className = "summary-file";
      const heading = document.createElement("div"); heading.className = "summary-file-heading";
      const action = { added: "추가", modified: "수정", deleted: "삭제" }[file.change] || "변경";
      heading.append(summaryText("span", `summary-file-action ${file.change}`, `${action}${applied ? "" : " 후보"}`));
      const matchingDiffs = diffs.filter((diff) => diff.path === file.path);
      const button = summaryText("button", "summary-file-button changed-file-button", file.path); button.type = "button";
      const evidence = document.createElement("details"); evidence.className = "summary-file-diff edit-diff-details";
      evidence.append(summaryText("summary", "", "이 변경의 코드 비교 보기"));
      for (const diff of matchingDiffs) evidence.append(summaryText("pre", "edit-diff-preview", diff.diff || ""));
      if (!matchingDiffs.length) evidence.append(summaryText("p", "summary-note", "이 기록에는 전체 비교가 없습니다. 아래 함수별 코드 근거를 확인하세요."));
      button.title = "이 기록의 코드 비교 열기 · 현재 파일은 변경하지 않음";
      button.addEventListener("click", () => { evidence.open = !evidence.open; if (evidence.open) evidence.scrollIntoView({ block: "nearest", behavior: "auto" }); });
      heading.append(button); row.append(heading);
      if (["comments", "formatting", "unknown"].includes(file.content_kind)) row.append(summaryText("p", "summary-note", { comments: "주석 변경", formatting: "서식 변경", unknown: "변경 종류를 확인하지 못했습니다." }[file.content_kind]));
      const entries = [...(summary.functions || []), ...(summary.other_changes || [])].filter((change) => change.path === file.path);
      for (const entry of entries) {
        const item = document.createElement("div"); item.className = "summary-change";
        item.append(summaryText("p", "summary-statement", `${applied ? "" : "후보: "}${entry.statement || `${entry.qualified_name || entry.name || "코드"} 변경`}`));
        const entryFacts = (entry.facts || []).filter((fact) => !facts.includes(String(fact)));
        if (entryFacts.length) { const list = document.createElement("ul"); list.className = "summary-entry-facts"; for (const fact of entryFacts) list.append(summaryText("li", "", fact)); item.append(list); }
        if (entry.before_snippet != null || entry.after_snippet != null) {
          const detail = summaryEvidence(entry);
          if (applied) detail.querySelectorAll(".summary-code-label")[1].textContent = "변경 후";
          item.append(detail);
        }
        row.append(item);
      }
      row.append(evidence); changes.append(row);
    }
    const omitted = Object.entries(summary.omitted || {}).filter(([, count]) => Number(count) > 0);
    if (summary.truncated || omitted.length) changes.append(summaryText("p", "summary-note", `상세 요약 일부를 생략했습니다. 집계는 전체 비교 기준입니다.${omitted.length ? ` (${omitted.map(([key, count]) => `${({ files: "파일", functions: "함수", other_changes: "기타 변경", facts: "변화" })[key] || key} ${count}개`) .join(" · ")})` : ""}`));
    for (const warning of summary.warnings || []) changes.append(summaryText("p", "summary-warning", warning));
    node.append(changes);
    const checks = document.createElement("section"); checks.className = "change-summary-section change-checks";
    checks.append(summaryText("h4", "", "확인 결과")); checks.append(verificationNode(result));
    if (result.function_tests?.errors?.length) for (const error of result.function_tests.errors) checks.append(summaryText("p", "summary-warning", typeof error === "string" ? error : error.message || "함수 검사 실패"));
    checks.append(summaryText("p", "summary-hardware-check", "실제 보드 동작: 별도 확인 필요"));
    checks.append(summaryText("p", "edit-preservation", preservationText(result.preservation)));
    checks.append(summaryText("p", "summary-note", "원문 일치는 수정하지 않은 코드의 보존 검사이며, 기능 동작을 보장하지 않습니다."));
    if (result.upload) checks.append(uploadResultNode(result.upload, result.saved));
    if (!applied) checks.append(summaryText("p", "summary-not-applied", application === "proposed" ? "검사 중인 후보입니다. 아직 프로젝트 파일에 적용하지 않았습니다." : "이 후보는 적용하지 않았습니다. 추가·수정·삭제 집계도 후보의 비교 결과입니다."));
    for (const warning of result.warnings || []) checks.append(summaryText("p", "summary-warning", warning));
    node.append(checks); return node;
  }
  function resultNode(result, phase) {
    if (result.change_summary?.schema_version === 1) return changeSummaryNode(result, phase);
    const node = document.createElement("section"); node.className = "edit-result";
    const heading = document.createElement("h4"); heading.textContent = result.saved ? "저장한 변경 내용" : "변경 초안 · 저장하지 않음"; node.append(heading);
    for (const file of result.changed_files || []) {
      const filePath = typeof file === "string" ? file : file.path;
      const button = document.createElement("button"); button.type = "button"; button.className = "changed-file-button"; button.textContent = filePath;
      button.addEventListener("click", () => openFile(filePath, true).catch(showError)); node.append(button);
    }
    node.append(verificationNode(result));
    const tests = result.function_tests;
    if (tests && (tests.reason || tests.errors?.length || tests.tests?.length)) {
      const details = document.createElement("details"); details.className = "edit-diff-details";
      const summary = document.createElement("summary"); summary.textContent = "함수 테스트 상세";
      const text = document.createElement("pre"); text.className = "edit-diff-preview";
      const lines = [];
      if (tests.reason) lines.push(tests.reason);
      for (const test of tests.tests || []) lines.push(typeof test === "string" ? test : `${test.name || test.id || "테스트"}: ${test.passed === true || test.status === "passed" ? "통과" : test.passed === false || test.status === "failed" ? "실패" : test.status || "결과 확인 불가"}`);
      for (const error of tests.errors || []) lines.push(typeof error === "string" ? error : error.message || JSON.stringify(error));
      text.textContent = lines.join("\n"); details.append(summary, text); node.append(details);
    }
    const preservation = document.createElement("p"); preservation.className = "edit-preservation"; preservation.textContent = preservationText(result.preservation); node.append(preservation);
    for (const diff of normalizeDiffs(result.diffs)) {
      const details = document.createElement("details"); details.className = "edit-diff-details";
      const summary = document.createElement("summary"); summary.textContent = `${diff.path} 변경 비교`;
      const preview = document.createElement("pre"); preview.className = "edit-diff-preview"; preview.textContent = diff.diff || "";
      details.append(summary, preview); node.append(details);
    }
    return node;
  }
  function receivePatchResult(result, complete = false) {
    state.patch ||= { raw: "", diffs: [], mode: "patch" };
    state.patch.result = { ...state.patch.result, ...result };
    if (result.diffs) state.patch.diffs = normalizeDiffs(result.diffs);
    $("diff-file").innerHTML = state.patch.diffs.map((diff) => `<option value="${esc(diff.path)}">${esc(diff.path)}</option>`).join("");
    $("patch-diff-tab").disabled = !state.patch.diffs.length;
    $("patch-state").textContent = complete ? result.saved ? "검사 완료 · 파일에 저장됨" : "검사 실패 · 원본 유지" : "변경 초안 확인 · 검사 중";
    $("patch-title").textContent = complete && result.saved ? "수정 결과" : "수정 초안";
    $("patch-checks").replaceChildren(verificationNode(state.patch.result));
    const preservation = document.createElement("span"); preservation.textContent = preservationText(state.patch.result.preservation); $("patch-checks").append(preservation);
    if (state.patch.diffs.length) showPatchView("diff");
    renderPendingSummary(state.patch.result, complete ? "final" : "candidate");
  }
  function renderPendingSummary(result, phase) {
    if (!state.pendingChat) return;
    state.pendingChat.querySelector(".pending-result-details")?.remove();
    state.pendingChat.querySelector(".pending-upload-result")?.remove();
    if (!result.change_summary) {
      if (result.upload) { const upload = uploadResultNode(result.upload, result.saved); upload.classList.add("pending-upload-result"); state.pendingChat.append(upload); }
      return;
    }
    const details = document.createElement("details"); details.className = "chat-change-details pending-result-details";
    details.open = phase === "final" && !result.saved;
    details.append(summaryText("summary", "", "변경 내용·검사 결과"), resultNode(result, phase));
    state.pendingChat.append(details);
    if (phase === "final") showPatchPanel(false);
    scrollChatResult(state.pendingChat);
  }
  function scrollChatResult(message) {
    const container = $("chat-messages"), candidate = message?.querySelector(".change-summary");
    const summary = candidate?.closest("details:not([open])") ? null : candidate;
    container.scrollTop = summary ? container.scrollTop + summary.getBoundingClientRect().top - container.getBoundingClientRect().top - 12 : container.scrollHeight;
  }
  async function syncPatchedFiles(result, previousPath) {
    state.project = await api("/api/project"); state.metadataBaseline = metadataSnapshot();
   
    const changed = (result.changed_files || []).map((file) => typeof file === "string" ? file : file.path);
    for (const filePath of changed) state.files.delete(filePath);
    await refreshWorkspace();
    state.openPaths = state.openPaths.filter((filePath) => state.workspace.files.some((file) => file.path === filePath));
    const target = state.workspace.files.some((file) => file.path === previousPath) ? previousPath : changed[0] || state.entrypoint;
    await openFile(target, true); await refreshCodeIndex();
  }
  async function refreshOrganization() {
    if (projectReadOnly()) return;
    const data = await api("/api/organization/suggest", {method:"POST",body:{}});
    if (data.suggestion) await refreshChat();
  }
  function organizationNode(message) {
    const proposal = message.organization, card = document.createElement("section");
    card.className = "organization-card";
    card.append(summaryText("strong", "", "기능별 파일 분리 제안"));
    card.append(summaryText("p", "", `${proposal.functions.join(", ")} → ${proposal.new_files.join(" · ")}`));
    card.append(summaryText("p", "supporting", "함수 본문을 보존하고 프로젝트 전체를 컴파일합니다. 완료 후 이 대화의 버전으로 저장하며 이전 상태로 되돌릴 수 있습니다."));
    if (proposal.status === "pending") {
      const actions=document.createElement("div"); actions.className="organization-actions";
      const accept=document.createElement("button");accept.type="button";accept.className="small-button organization-action";accept.textContent="기능별로 분리";
      accept.disabled=state.busy || projectReadOnly();
      accept.addEventListener("click",async()=>{
        const draft=$("prompt").value;
        await generate({organization_id:message.id,prompt:proposal.request});
        if (draft.trim()) { $("prompt").value=draft; scheduleSave(); }
      });
      const dismiss=document.createElement("button");dismiss.type="button";dismiss.className="quiet-button organization-action";dismiss.textContent="현재 구조 유지";
      dismiss.disabled=state.busy || projectReadOnly();
      dismiss.addEventListener("click",async()=>{
        if(state.busy)return;
        setBusy(true);
        try {await api(`/api/organization/${encodeURIComponent(message.id)}/dismiss`,{method:"POST",body:{}});await refreshChat();}
        catch(error){showError(error);}finally{setBusy(false);}
      });
      actions.append(accept,dismiss);card.append(actions);
    } else card.append(summaryText("p","supporting",proposal.status==="applied"?"분리 완료 · 해당 대화의 버전 기록에서 복원할 수 있습니다.":"현재 구조 유지 선택 · 같은 함수 묶음을 반복 제안하지 않습니다."));
    return card;
  }
  function chatEntry(message) {
    const node = document.createElement("article");
    if (message.id) node.dataset.messageId = message.id;
    if (message.request_id) node.dataset.requestId = message.request_id;
    if (message.role === "system") {
      node.className = "chat-system-event";
      node.textContent = message.content || "프로젝트의 작업 시점을 변경했습니다.";
      return node;
    }
    const user = message.role === "user";
    node.className = `chat-message ${user ? "user" : "assistant"}${message.status === "error" || message.status === "failed" ? " failed" : ""}`;
    node.innerHTML = `<div class="chat-message-header"><span>${user ? "요청" : "SingSingAI Studio"}</span></div><div class="chat-message-body"></div>`;
    const body = node.querySelector(".chat-message-body");
    body.textContent = !user && message.change_summary && message.status !== "needs_input" ? "" : !user && message.content_type !== "error" && message.status !== "error" && (message.content_type === "code" || message.mode === "patch")
      ? (message.saved ? message.mode === "patch" ? "요청한 부분을 수정하고 변경한 파일을 저장했습니다." : "코드 작성을 완료하고 프로젝트에 저장했습니다." : "생성 결과가 검사를 통과하지 못했습니다. 이전 코드를 유지했습니다.")
      : String(message.content || (message.status === "cancelled" ? "작업이 중단되었습니다." : ""));
    if (user || (message.id && message.content && body.textContent === message.content && message.content_type !== "error")) body.translate = false;
    if (!user && !message.change_summary && message.mode !== "patch" && (message.status === "complete" || message.status === "completed" || message.code_sha256 || message.status === "success")) {
      const fileButton = document.createElement("button"); fileButton.className = "chat-message-file"; fileButton.type = "button";
      fileButton.textContent = `{ } ${state.entrypoint} · 현재 파일`; fileButton.addEventListener("click", () => openFile(state.entrypoint).catch(showError)); node.append(fileButton);
    }
    if (!user && message.organization) node.append(organizationNode(message));
    if (!user && message.recovery) node.append(recoveryNode(message.recovery, message.diagnostic, [...state.chat].reverse().find((m) => m.role === "assistant")?.id === message.id));
    if (!user && message.metrics) {
      const detail = document.createElement("p"); detail.className = "chat-message-detail";
      detail.textContent = `${message.model || "로컬 모델"} · ${seconds(message.metrics.request_total_seconds)}${finite(message.metrics.tokens_per_second) ? ` · ${Number(message.metrics.tokens_per_second).toFixed(1)} 토큰/초` : ""}`; node.append(detail);
    }
    if (!user && !message.change_summary && message.content_type === "code" && message.mode !== "patch") {
      const history = document.createElement("details"); history.className = "chat-code-history";
      const summary = document.createElement("summary"); summary.textContent = "이때 작성한 코드";
      const code = document.createElement("pre"); code.textContent = message.content || ""; history.append(summary, code); node.append(history);
    }
    if (!user && message.change_summary) {
      if (message.saved) {
        node.querySelector(".chat-message-body").textContent = "요청한 코드를 작성하고 저장했습니다.";
        const receipt = document.createElement("div"); receipt.className = "chat-result-receipt";
        const files = Array.isArray(message.changed_files) ? message.changed_files : [];
        if (files.length) receipt.append(summaryText("span", "", files.length === 1 ? files[0].split("/").at(-1) : `${files.length}개 파일 변경`));
        if (message.build) receipt.append(summaryText("span", message.build.success ? "check-pass" : "check-failed", message.build.success ? "컴파일 통과" : "컴파일 실패"));
        node.append(receipt);
        const detail = document.createElement("details"); detail.className = "chat-change-details";
        detail.append(summaryText("summary", "", "변경 내용·검사 결과"), resultNode(message, "final")); node.append(detail);
      } else node.append(resultNode(message, "final"));
    }
    else if (!user && message.mode === "patch") {
      if (message.plan) node.append(planNode(message.plan));
      if (message.changed_files || message.build || message.function_tests) node.append(resultNode(message));
    }
    if (!user && !message.change_summary && message.upload) node.append(uploadResultNode(message.upload, message.saved));
    if (!user && message.revision_id) {
      const revision = state.revisions?.revisions.find((entry) => entry.id === message.revision_id);
      if (revision) { node.dataset.revisionId = revision.id; node.append(revisionActions(revision)); }
    }
    return node;
  }
  async function refreshChat() {
    const data = await api("/api/chat");
    const fresh = data.messages || [];
    const ids = new Set(fresh.map((message) => message.id));
    const overlap = state.chat.some((message) => ids.has(message.id));
    const older = overlap ? state.chat.filter((message) => !ids.has(message.id)) : [];
    state.chat = [...older, ...fresh];
    state.workflow = data.workflow || null;
    if (!older.length) { state.chatHasMore = Boolean(data.has_more); state.chatBefore = data.before_cursor; }
    renderChat();
  }
  async function loadOlderChat() {
    if (state.loadingOlderChat || !state.chatHasMore || !state.chatBefore) return;
    state.loadingOlderChat = true;
    const button = $("load-earlier-chat"); if (button) button.disabled = true;
    const height = $("chat-messages").scrollHeight, top = $("chat-messages").scrollTop;
    try {
      const data = await api(`/api/chat?before=${encodeURIComponent(state.chatBefore)}&limit=100`);
      const existing = new Set(state.chat.map((message) => message.id));
      state.chat = [...(data.messages || []).filter((message) => !existing.has(message.id)), ...state.chat];
      state.chatHasMore = Boolean(data.has_more); state.chatBefore = data.before_cursor;
      renderChat(false); $("chat-messages").scrollTop = top + $("chat-messages").scrollHeight - height;
    } catch (error) { showError(error); if (button) button.disabled = false; }
    finally { state.loadingOlderChat = false; }
  }
  function renderChat(scrollToEnd = true) {
    // Preserve the viewer and its event handlers before replacing chat nodes.
    showPatchPanel(false);
    renderConversationList();
    if (!state.chat.length) {
      $("chat-messages").innerHTML = '<div class="chat-welcome"><div class="welcome-icon" aria-hidden="true"><span class="studio-icon icon-cpu"></span></div><h3>스케치 작성 시작</h3><p>보드와 부품, 원하는 동작을 알려주세요.<br>.ino 코드를 작성하고 컴파일합니다.</p><div class="prompt-suggestions"><button id="example-prompt" class="example-prompt" type="button">LED 깜빡이기 <small>시작 예제</small></button><button data-prompt="2번 핀의 INPUT_PULLUP 버튼을 누르면 내장 LED가 켜지게 해줘." class="example-prompt" type="button">버튼으로 LED 제어 <small>디지털 입력</small></button><button data-prompt="A0의 아날로그 값을 500ms마다 시리얼 모니터에 출력해줘. 통신 속도는 115200으로 해줘." class="example-prompt" type="button">센서 값 읽기 <small>시리얼 출력</small></button></div></div>';
      return;
    }
    $("chat-messages").replaceChildren(...state.chat.map(chatEntry));
    if (state.workflow && !state.chat.some(message => message.recovery?.job_id === state.workflow.job_id && message.recovery?.state === "needs_input")) $("chat-messages").append(recoveryNode(state.workflow));
    if (state.chatHasMore) {
      const button = document.createElement("button"); button.id = "load-earlier-chat"; button.className = "load-earlier-chat"; button.type = "button"; button.textContent = "이전 대화 불러오기"; button.addEventListener("click", loadOlderChat); $("chat-messages").prepend(button);
    }
    if (scrollToEnd) scrollChatResult($("chat-messages").lastElementChild);
  }
  function revisionLabel(revision) {
    return `v${revision?.sequence ?? revision?.version_number ?? "—"}`;
  }
  function jumpToConversation(requestId, messageId) {
    showHistory(false); $("conversation-menu").open = false;
    const messages = [...$("chat-messages").querySelectorAll("[data-message-id]")];
    const node = messages.find(n => messageId && n.dataset.messageId === messageId) || messages.find(n => requestId && n.dataset.requestId === requestId);
    if (!node) return toast("이전 대화를 불러온 뒤 다시 이동하세요.");
    messages.forEach(n => n.classList.remove("focused-request")); node.classList.add("focused-request");
    node.scrollIntoView({ block: "start", behavior: "auto" });
    setTimeout(() => node.classList.remove("focused-request"), 2200);
  }
  function renderConversationList() {
    const prompts = state.chat.filter(m => m.role === "user");
    $("conversation-count").textContent = prompts.length;
    $("conversation-list").replaceChildren(...prompts.slice().reverse().map(message => {
      const revision = state.revisions?.revisions.find(r => r.request_id === message.request_id);
      const button = document.createElement("button"); button.className = "conversation-jump"; button.type = "button";
      const label = document.createElement("span"); label.textContent = revision ? revisionLabel(revision) : "요청";
      const excerpt = document.createElement("bdi");
      excerpt.textContent = String(message.content || "요청").slice(0, 100);
      if (message.content) excerpt.translate = false;
      button.append(label, excerpt);
      button.addEventListener("click", () => jumpToConversation(message.request_id, message.id)); return button;
    }));
    if (!prompts.length) $("conversation-list").textContent = "아직 대화가 없습니다.";
    if (state.chatHasMore) {
      const button = summaryText("button", "conversation-jump", "이전 대화 더 불러오기"); button.type = "button";
      button.addEventListener("click", loadOlderChat); $("conversation-list").append(button);
    }
  }
  async function previewRevision(id) {
    if (state.busy) return;
    if (hasLocalChanges()) return toast("편집 중인 내용을 먼저 저장한 뒤 버전을 비교하세요.");
    try {
      const data = await api(`/api/revisions/${encodeURIComponent(id)}/preview`);
      state.patch = {diffs:data.diffs, raw:"", mode:"preview"};
      $("patch-title").textContent = `${revisionLabel(data.revision)} 변경 보기`;
      $("patch-state").textContent = "현재 코드와 비교 · 코드는 변경되지 않음";
      $("patch-checks").replaceChildren();
      $("diff-file").innerHTML = data.diffs.map(d => `<option value="${esc(d.path)}">${esc(d.path)}</option>`).join("");
      $("patch-diff-tab").disabled = !data.diffs.length;
      $("patch-draft").textContent = data.diffs.length ? "변경 비교 탭에서 현재 코드와 이 버전의 차이를 확인하세요." : "현재 코드와 동일합니다.";
      showPatchView(data.diffs.length ? "diff" : "draft"); showPatchPanel(true);
    } catch(error) { showError(error); }
  }
  function revisionAncestors() {
    const records = state.revisions?.revisions || [];
    const ancestors = new Set(); let id = state.revisions?.current_revision_id;
    while (id && !ancestors.has(id)) { ancestors.add(id); id = records.find((entry) => entry.id === id)?.parent_id; }
    return ancestors;
  }
  function hasLocalChanges() {
    return [...state.files.values()].some((file) => file.dirty) || Boolean(state.metadataBaseline && ["assignments", "library_ids", "model"].some((key) => JSON.stringify(state.project?.[key]) !== JSON.stringify(state.metadataBaseline[key])));
  }
  function renderRevisionSummary() {
    const data = state.revisions;
    if (!data) return;
    const current = data.revisions.find((entry) => entry.id === data.current_revision_id);
    const dirty = data.has_uncommitted_changes || hasLocalChanges();
    $("current-version").textContent = current ? `${revisionLabel(current)}${dirty ? "에서 수정 중" : " · 현재 코드"}` : "아직 보관된 버전 없음";
    $("current-version").classList.toggle("modified", Boolean(dirty));
    $("revision-context").textContent = hasLocalChanges() ? "저장하지 않은 변경" : dirty ? "직접 수정 중" : "파일·보드 설정 포함";
    $("revision-count").textContent = data.revisions.length;
    document.querySelectorAll(".revision-actions[data-revision-id]").forEach((actions) => {
      const active = actions.dataset.revisionId === data.current_revision_id;
      actions.querySelector(".restore-revision").disabled = state.busy || active && !dirty;
      if (active) actions.querySelector(".revision-current").textContent = dirty ? "현재 작업의 기준" : "현재 코드";
    });
  }
  function revisionActions(revision) {
    const actions = document.createElement("div"); actions.className = "revision-actions"; actions.dataset.revisionId = revision.id;
    const badge = document.createElement("span"); badge.className = "revision-badge"; badge.textContent = revisionLabel(revision); actions.append(badge);
    const current = state.revisions?.current_revision_id === revision.id;
    const dirty = state.revisions?.has_uncommitted_changes || hasLocalChanges();
    const label = document.createElement("span"); label.className = "revision-current";
    label.textContent = current ? dirty ? "현재 작업의 기준" : "현재 코드" : revisionAncestors().has(revision.id) ? "이전 버전" : "다른 작업 기록";
    actions.append(label);
    if (revision.scope === "code_only") { const legacy = document.createElement("span"); legacy.className = "revision-legacy"; legacy.textContent = "이전 기록 · 코드만 복원"; actions.append(legacy); }
    const button = document.createElement("button"); button.type = "button"; button.className = "restore-revision"; button.dataset.revisionId = revision.id;
    button.dataset.restoreRevision = revision.id;
    const preview = document.createElement("button"); preview.type = "button"; preview.textContent = "변경 보기"; preview.disabled = state.busy;
    preview.addEventListener("click", () => previewRevision(revision.id)); actions.append(preview);
    button.textContent = current && !dirty ? "사용 중" : "이 버전으로 복원"; button.disabled = state.busy || current && !dirty;
    button.addEventListener("click", () => restoreRevision(revision.id)); actions.append(button);
    return actions;
  }
  function renderRevisions() {
    renderRevisionSummary();
    const rows = (state.revisions?.revisions || []).slice().sort((a, b) => Number(b.id === state.revisions.current_revision_id) - Number(a.id === state.revisions.current_revision_id) || b.sequence - a.sequence);
    $("revision-list").replaceChildren(...rows.map((revision) => {
      const node = document.createElement("article"); node.className = `revision-item${revision.id === state.revisions.current_revision_id ? " current" : ""}`; node.dataset.revisionId = revision.id;
      const caption = document.createElement("p"); caption.className = "revision-caption"; caption.textContent = revision.user_prompt || (revision.label === "부분 수정 전 작업 상태" ? "자동 보관 · 변경 전 코드" : revision.label) || (revision.kind === "checkpoint" ? "자동 보관 · 이동 전 코드" : "보관된 코드");
      const detail = document.createElement("p"); detail.className = "revision-detail";
      if (revision.user_prompt) caption.translate = false;
      const date = new Date(revision.created_at);
      const parent = state.revisions.revisions.find((entry) => entry.id === revision.parent_id);
      detail.textContent = `${Number.isNaN(date.getTime()) ? "" : date.toLocaleString(document.documentElement.lang, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}${parent ? ` · ${revisionLabel(parent)}에서 이어짐` : ""}${revision.file_count != null ? ` · 파일 ${revision.file_count}개` : ""}`;
      const actions = revisionActions(revision);
      if (revision.request_id || revision.source_message_id) {
        const chat = summaryText("button", "version-chat-link", "해당 대화"); chat.type = "button";
        chat.addEventListener("click", () => jumpToConversation(revision.request_id, revision.source_message_id)); actions.append(chat);
      }
      node.append(caption, detail, actions); return node;
    }));
    if (!rows.length) $("revision-list").innerHTML = '<p class="revision-empty">코드 작성이 완료되면 여기에 버전이 남습니다. 현재 작업 상태를 직접 보관할 수도 있습니다.</p>';
  }
  window.addEventListener("studio-language-change", renderRevisions);
  async function refreshRevisions() {
    state.revisions = await api("/api/revisions"); renderRevisions();
    scheduleChanges();
  }
  function showHistory(open) {
    $("revision-panel").hidden = !open; $("chat-messages").hidden = open;
    $("history-button").setAttribute("aria-expanded", String(open));
    $("history-button").classList.toggle("active", open);
    $("history-button").setAttribute("aria-selected", String(open));
    $("assistant-chat-tab").setAttribute("aria-selected", String(!open));
    $("chat-navigation").hidden = open;
    document.querySelector(".chat-composer").hidden = open;
    document.querySelector(".generation-feedback").hidden = open;
  }
  async function reloadRestoredProject(project) {
    state.project = project || await api("/api/project");
    renderFrameworkLabel();
    state.board = await api("/api/board");
    state.project.assignments ||= []; state.project.library_ids ||= [];
    state.metadataBaseline = metadataSnapshot();
    state.files.clear(); state.openPaths = []; state.activePath = null;
    $("prompt").value = state.project.prompt || ""; $("model-select").value = state.project.model || "auto";
    renderHardwareSupport();
    await refreshWorkspace(); await openFile(state.entrypoint, true);
    await refreshLibraries(); await refreshRevisions(); await refreshChat(); await refreshCodeIndex(); await validate();
    $("save-state").textContent = unnamedSketch() ? "저장 전 · 임시 보관" : (sketchNeedsSave() ? "스케치 저장 필요 · 작업 보관됨" : "스케치 저장됨");
    $("build-state").textContent = projectReadOnly() ? "보관한 버전 · 읽기 전용" : "버전 복원 · 다시 컴파일 필요"; $("build-summary").hidden = true;
    $("build-log").textContent = projectReadOnly() ? "이전 형식의 파일과 설정을 원본 그대로 열었습니다. 이 버전에서는 편집·컴파일·업로드를 실행하지 않습니다. 새 Arduino 프로젝트를 시작하면 작성할 수 있습니다." : "프로젝트를 이전 상태로 되돌렸습니다. 보드에 업로드하기 전에 다시 컴파일하세요.";
    $("build-log").classList.remove("failed"); renderMetrics();
    state.patch = null; showPatchPanel(false); $("patch-draft").textContent = ""; $("patch-diff").textContent = ""; $("patch-checks").replaceChildren();
  }
  async function restoreRevision(id) {
    if (state.busy) return;
    clearError(); captureDraft(); clearTimeout(saveTimer); setBusy(true, "restore");
    $("revision-status").textContent = "현재 편집 내용을 저장하고 작업 시점을 변경합니다…";
    let restored = false;
    try {
      await saveChain; await saveOpenFiles(); await saveProject();
      await refreshRevisions();
      const result = await api(`/api/revisions/${encodeURIComponent(id)}/restore`, { method: "POST", body: { expected_workspace_revision: state.revisions.workspace_revision } });
      restored = true;
      await reloadRestoredProject(result.project);
      const label = revisionLabel(result.revision);
      const warnings = Array.isArray(result.warnings) ? result.warnings.filter(Boolean).join(" ") : "";
      $("revision-status").textContent = `${label}로 되돌렸습니다. 이전 작업 상태와 이후 기록은 버전 기록에 보관되어 있습니다.${warnings ? ` ${warnings}` : ""}`;
      setGenerationState(`${label}${projectReadOnly() ? "를 읽기 전용으로 열었습니다. 새 Arduino 프로젝트에서 작성할 수 있습니다." : "의 코드로 이어서 작업할 수 있습니다."}${warnings ? ` ${warnings}` : ""}`);
      toast(`${label}로 되돌렸습니다. 이동 전 상태도 보관했습니다.`);
    } catch (error) { const message = `${restored ? "복원은 완료했지만 화면을 갱신하지 못했습니다. 새로고침해 주세요." : "복원을 중단했습니다."} ${error.message}`; $("revision-status").textContent = message; showError(message); }
    finally { setBusy(false); renderRevisions(); renderChat(); }
  }
  async function createCheckpoint() {
    if (state.busy) return;
    clearError(); captureDraft(); clearTimeout(saveTimer); setBusy(true, "checkpoint");
    $("revision-status").textContent = "현재 파일과 보드 설정을 보관합니다…";
    try {
      await saveChain; await saveOpenFiles(); await saveProject(); await refreshRevisions();
      const result = await api("/api/revisions/checkpoint", { method: "POST", body: { expected_workspace_revision: state.revisions.workspace_revision, label: "직접 보관한 작업 상태" } });
      await refreshRevisions();
      $("revision-status").textContent = `${revisionLabel(result.checkpoint_revision)}에 현재 상태를 보관했습니다.`;
      toast("현재 코드와 설정을 체크포인트로 보관했습니다.");
    } catch (error) { $("revision-status").textContent = `보관하지 못했습니다. ${error.message}`; showError(error); }
    finally { setBusy(false); renderRevisions(); renderChat(); }
  }
  function requestNewProject(mode = "new") {
    if (state.busy || !state.project) return;
    if (mode !== "duplicate") { newUntitledSketch().catch(showError); return; }
    state.projectAction = mode === "duplicate" ? "duplicate" : "new";
    const duplicate = state.projectAction === "duplicate";
    $("file-menu").open = false;
    $("project-start-title").textContent = duplicate ? "프로젝트 복제" : "새 프로젝트";
    $("project-start-description").textContent = duplicate ? "현재 코드·파일·대화·버전 기록·라이브러리를 독립된 프로젝트로 복사합니다. 원본은 최근 프로젝트에서 다시 열 수 있습니다." : "기본 코드만 있는 새 프로젝트를 만듭니다. 기존 작업은 최근 프로젝트에서 다시 열 수 있습니다.";
    $("project-name").value = duplicate ? `${state.project.name || "프로젝트"} 복사본`.slice(0,80) : "새 프로젝트";
    $("confirm-project-start").textContent = duplicate ? "복제본 만들기" : "프로젝트 만들기";
    $("project-start-status").textContent = "";
    $("project-start-dialog").showModal(); $("project-name").focus(); $("project-name").select();
  }
  async function newUntitledSketch() {
    closeMenus(); await saveAll(false, false); setBusy(true, "project-switch");
    try {
      const result = await api("/api/projects/new", {method:"POST", body:{comment_language:commentLanguage(), expected_workspace_revision:state.revisions.workspace_revision}});
      await activateOpenedProject(result);
    } finally { setBusy(false); }
  }
  function commentLanguage() { return $("comment-language").value === "en" ? "en" : "ko"; }
  async function activateOpenedProject(result) {
    if (!result.opened) throw new Error("프로젝트를 열지 못했습니다.");
    if (window.pywebview?.api?.reset_project_file) await window.pywebview.api.reset_project_file();
    location.reload();
  }
  async function startFrameworkProject() {
    if (state.busy || !state.project) return;
    const name=$("project-name").value.trim();
    if(!name) { $("project-start-status").textContent="프로젝트 이름을 입력하세요."; $("project-name").focus(); return; }
    try {
      await saveAll(false,false); setBusy(true,"project-switch");
      $("project-start-status").textContent="현재 작업을 보관하고 프로젝트를 준비합니다…";
      const result=await api(`/api/projects/${state.projectAction === "duplicate" ? "duplicate" : "new"}`,{method:"POST",body:{name,comment_language:commentLanguage(),expected_workspace_revision:state.revisions.workspace_revision}});
      await activateOpenedProject(result);
    } catch(error) { $("project-start-status").textContent=error.message; showError(error); }
    finally { setBusy(false); }
  }
  async function showRecentProjects() {
    if(state.busy)return;
    $("file-menu").open=false;
    try {
      const data=await api("/api/projects");
      $("recent-projects-list").replaceChildren(...data.projects.filter(project=>project.framework !== "espidf").map(project=>{
        const button=summaryText("button","recent-project","");
        const name=summaryText("bdi","",project.name); name.translate=false; button.append(name);
        if (project.current) button.append(" · 현재 프로젝트");
        button.type="button";button.disabled=project.current;button.dataset.profile=project.profile;button.dataset.current=String(project.current);
        button.addEventListener("click",async()=>{
          try { await saveAll(false,false);setBusy(true,"project-switch");
            const result=await api("/api/projects/switch",{method:"POST",body:{profile:project.profile,expected_workspace_revision:state.revisions.workspace_revision}});
            await activateOpenedProject(result);
          }catch(error){showError(error);}finally{setBusy(false);}
        }); return button;
      }));
      $("recent-projects-dialog").showModal();
    }catch(error){showError(error);}
  }
  async function runConversationCommand(prompt) {
    if (!/(되돌|돌아가|복원|롤백|undo|방금.*취소)/i.test(prompt)) return false;
    captureDraft(); clearTimeout(saveTimer); setBusy(true,"command");
    try {
      await saveChain;await saveOpenFiles();await saveProject();await refreshRevisions();
      const result=await api("/api/conversation/command",{method:"POST",body:{prompt,expected_workspace_revision:state.revisions.workspace_revision}});
      if(!result.handled)return false;
      showHistory(false);
      if(result.restored) { await reloadRestoredProject(result.project); $("prompt").value=""; await saveProject(); }
      await refreshRevisions();await refreshChat();
      setGenerationState([result.message,...(result.warnings||[])].join(" "));
      return true;
    }catch(error){showError(error);setGenerationState(error.message,"failed");return true;}
    finally{setBusy(false);}
  }
  function startChat(prompt) {
    $("chat-messages").querySelector(".chat-welcome")?.remove();
    $("chat-messages").append(chatEntry({ role: "user", content: prompt }));
    state.pendingChat = chatEntry({ role: "assistant", content: "선택한 AI 연결을 준비하고 있습니다." });
    $("chat-messages").append(state.pendingChat);
    $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
  }
  function updateChat(message, mode = "") {
    if (!state.pendingChat) return;
    state.pendingChat.querySelector(".chat-message-body").textContent = message;
    state.pendingChat.classList.toggle("failed", mode === "failed");
    scrollChatResult(state.pendingChat);
  }
  function installResizers() {
    const workbench = $("workbench"), handle = $("resize-right");
    const storageKey = "hardware-studio.sketch-split.v1", defaultRatio = .55;
    let ratio = defaultRatio, pointer = null;
    try {
      const saved = localStorage.getItem(storageKey), value = Number(saved);
      if (saved !== null && Number.isFinite(value) && value > 0 && value < 1) ratio = value;
    } catch (_) { /* Resizing still works when local storage is unavailable. */ }
    const bounds = () => {
      const box = workbench.getBoundingClientRect(), style = getComputedStyle(workbench);
      const left = parseFloat(style.paddingLeft) || 0, right = parseFloat(style.paddingRight) || 0;
      const grip = handle.getBoundingClientRect().width;
      const width = Math.max(1, workbench.clientWidth - left - right - grip);
      return {width, start:box.left + left + grip / 2, min:320 / width, max:1 - 300 / width};
    };
    const persist = () => { try { localStorage.setItem(storageKey, String(ratio)); } catch (_) {} };
    const apply = () => {
      const {min, max} = bounds();
      const visibleRatio = min <= max ? Math.max(min, Math.min(max, ratio)) : defaultRatio;
      workbench.style.setProperty("--sketch-code-track", `${visibleRatio}fr`);
      workbench.style.setProperty("--sketch-chat-track", `${1 - visibleRatio}fr`);
      const percent = Math.round(visibleRatio * 100);
      handle.setAttribute("aria-valuemin", String(Math.round(Math.min(min, 1) * 100)));
      handle.setAttribute("aria-valuemax", String(Math.round(Math.max(max, 0) * 100)));
      handle.setAttribute("aria-valuenow", String(percent));
      handle.setAttribute("aria-valuetext", `코드 ${percent}%, 채팅 ${100 - percent}%`);
    };
    const change = value => {
      const {min, max} = bounds();
      if (min > max) return;
      ratio = Math.max(min, Math.min(max, value)); apply();
    };
    handle.title = "드래그하여 코드·채팅 너비 조절 · 두 번 클릭하면 기본 비율";
    handle.setAttribute("aria-label", "코드·채팅 너비 조절");
    handle.setAttribute("aria-controls", "sketch-editor sketch-assistant");
    document.querySelector(".code-panel").id = "sketch-editor";
    document.querySelector(".assistant-panel").id = "sketch-assistant";
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || pointer !== null) return;
      event.preventDefault(); pointer = event.pointerId;
      handle.setPointerCapture(pointer); handle.focus();
      handle.classList.add("dragging"); document.body.classList.add("resizing-sketch");
    });
    handle.addEventListener("pointermove", event => {
      if (event.pointerId !== pointer) return;
      const {width, start} = bounds(); change((event.clientX - start) / width);
    });
    const end = event => {
      if (event.pointerId !== pointer) return;
      const released = pointer; pointer = null;
      if (handle.hasPointerCapture(released)) handle.releasePointerCapture(released);
      handle.classList.remove("dragging"); document.body.classList.remove("resizing-sketch"); persist();
    };
    for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) handle.addEventListener(event, end);
    handle.addEventListener("dblclick", () => { ratio = defaultRatio; apply(); persist(); });
    handle.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const {min, max} = bounds();
      const current = Math.max(min, Math.min(max, ratio));
      change(event.key === "Home" ? min : event.key === "End" ? max : current + (event.key === "ArrowRight" ? 1 : -1) * (event.shiftKey ? .05 : .01));
      persist();
    });
    new ResizeObserver(apply).observe(workbench);
    apply();
  }

  async function api(path, options = {}) {
    const init = { ...options };
    if (init.body && !(init.body instanceof FormData)) {
      init.headers = { "Content-Type": "application/json", ...init.headers };
      if (typeof init.body !== "string") init.body = JSON.stringify(init.body);
    }
    const response = await fetch(path, init);
    const type = response.headers.get("content-type") || "";
    const data = type.includes("json") ? await response.json() : await response.text();
    if (!response.ok) throw new Error(errorText(data, response.status));
    return data;
  }

  function errorText(data, status) {
    if (typeof data === "string") return data || `요청 실패 (${status})`;
    const value = data?.detail ?? data?.message ?? data?.error;
    if (Array.isArray(value)) return value.map((e) => e.msg ?? e.message ?? JSON.stringify(e)).join(" / ");
    if (typeof value === "object" && value) {
      const messages = [value.message];
      for (const section of [value.validation, value.hardware, value.code]) {
        for (const error of section?.errors || []) messages.push(error.message || error.code);
      }
      return messages.filter(Boolean).join(" / ") || JSON.stringify(value);
    }
    return value || `요청 실패 (${status})`;
  }

  function showError(error) {
    $("global-alert").textContent = error instanceof Error ? error.message : String(error);
    $("global-alert").hidden = false;
  }
  function clearError() { $("global-alert").hidden = true; }
  function toast(message) {
    clearTimeout(toastTimer);
    $("toast").textContent = message;
    $("toast").hidden = false;
    toastTimer = setTimeout(() => { $("toast").hidden = true; }, 3200);
  }
  function setGenerationState(message, mode = "") {
    $("generation-state").textContent = message;
    $("generation-state").className = `generation-state ${mode}`;
    updateChat(message, mode);
  }
  function lockNewControls(container) {
    if (!state.busy && !projectReadOnly()) return;
    container.querySelectorAll("button,input,select").forEach((element) => {
      if (!disabledBeforeBusy.has(element)) disabledBeforeBusy.set(element, element.disabled);
      element.disabled = true;
    });
  }
  let buildProgressTimer, buildProgressRun = 0;
  function trackBuildProgress(enabled, label) {
    clearTimeout(buildProgressTimer); const run = ++buildProgressRun;
    if (!enabled || !["generate", "compile"].includes(label)) return;
    async function poll() {
      try {
        const progress = await api("/api/build-progress");
        if (run !== buildProgressRun || !state.busy) return;
        if (progress.active) {
          const steps = finite(progress.current) && finite(progress.total) ? ` · 현재 빌드 ${progress.current}/${progress.total}단계` : "";
          const text = `컴파일 중 · ${Number(progress.elapsed_seconds || 0).toFixed(1)}초 · ${progress.phase || "환경 준비"}${steps}`;
          $("build-state").textContent = text;
          showBuildLog(progress.message, progress.log_tail, "컴파일 환경을 준비하고 있습니다. 첫 빌드는 기본 구성요소까지 빌드하므로 더 오래 걸릴 수 있습니다.");
          $("build-log").scrollTop = $("build-log").scrollHeight;
          $("stream-state").textContent = text;
          if (label === "generate") { setGenerationState(text, "working"); $("generate-button").querySelector("span:last-child").textContent = "컴파일 중…"; }
        }
      } catch { /* Older/test servers may not expose progress; the request still owns its final result. */ }
      if (run === buildProgressRun && state.busy) buildProgressTimer = setTimeout(poll, 750);
    }
    buildProgressTimer = setTimeout(poll, 100);
  }
  function setBusy(busy, label = "") {
    state.busy = busy;
    trackBuildProgress(busy, label);
    if (busy) {
      disabledBeforeBusy.clear();
      document.querySelectorAll(".hardware-panel button, .hardware-panel input, .hardware-panel select, #generate-button, #compile-button, #board-select, #upload-button, #upload-mode, #refresh-ports, #model-select, #edit-scope, #symbol-select, #prompt, #port-select, #save-code, #clear-chat, #checkpoint-button, #archive-start-button, .restore-revision, .organization-action").forEach((element) => {
        disabledBeforeBusy.set(element, element.disabled);
        element.disabled = true;
      });
      $("code-editor").readOnly = true;
    } else {
      disabledBeforeBusy.forEach((disabled, element) => { if (element.isConnected) element.disabled = disabled; });
      $("code-editor").readOnly = state.fileLoading || projectReadOnly() || Boolean(state.files.get(state.activePath)?.read_only);
      $("save-code").disabled = Boolean(state.files.get(state.activePath)?.read_only);
      renderPorts(state.ports);
      $("compile-button").disabled = !state.project;
      $("checkpoint-button").disabled = !state.revisions;
    }
    $("generate-button").querySelector("span:last-child").textContent = busy && label === "generate" ? "작성 중…" : "전송";
    $("compile-button").textContent = busy && label === "compile" ? "컴파일 중…" : "컴파일";
    $("upload-button").textContent = busy && label === "upload" ? "업로드 중…" : "업로드";
    $("stream-state").textContent = busy && label === "generate" ? "AI에서 수신 중" : busy ? "작업 진행 중" : projectReadOnly() || state.files.get(state.activePath)?.read_only ? "읽기 전용" : "편집 가능";
    $("stream-state").classList.toggle("active", busy && label === "generate");
    renderUploadMode();
    renderHardwareSupport();
    renderRevisionSummary();
    applyProjectAccess();
    modelLibrary?.render();
  }

  function updateProjectFromInputs() {
    if (!state.project) return;
    if (!state.workspace) state.project.code = $("code-editor").value;
    state.project.prompt = $("prompt").value;
    state.project.model = $("model-select").value;
  }
  function metadataSnapshot() {
    return JSON.parse(JSON.stringify(Object.fromEntries(["assignments", "library_ids", "prompt", "model"].map((key) => [key, state.project[key]]))));
  }
  function saveProject() {
    if (projectReadOnly()) return Promise.resolve(state.project);
    if (!state.project) return Promise.resolve();
    clearTimeout(saveTimer);
    updateProjectFromInputs();
    const fullSnapshot = metadataSnapshot();
    const snapshot = state.workspace ? Object.fromEntries(Object.entries(fullSnapshot).filter(([key, value]) => !state.metadataBaseline || JSON.stringify(value) !== JSON.stringify(state.metadataBaseline[key]))) : JSON.parse(JSON.stringify(state.project));
    const sequence = ++saveSequence;
    $("save-state").textContent = "저장 중…";
    saveChain = saveChain.catch(() => {}).then(() => Object.keys(snapshot).length ? api("/api/project", { method: "PUT", body: snapshot }) : api("/api/project")).then((result) => {
      // Source writes belong to the SHA-guarded file API. Metadata saves must
      // never put a stale in-memory sketch back over a newer disk version.
      state.project.code = result.code;
      state.project.workspace_revision = result.workspace_revision;
      if ("library_ids" in snapshot) { state.project.library_ids = result.library_ids; renderLibraries(); }
      state.metadataBaseline ||= fullSnapshot;
      for (const key of Object.keys(snapshot)) if (key in fullSnapshot) state.metadataBaseline[key] = JSON.parse(JSON.stringify(result[key]));
      if (sequence === saveSequence) $("save-state").textContent = [...state.files.values()].some((file) => file.dirty) ? "저장하지 않은 변경" : (sketchNeedsSave() ? "스케치 저장 필요 · 작업 보관됨" : "스케치 저장됨");
      return result;
    }).catch((error) => {
      $("save-state").textContent = "저장 실패";
      throw error;
    });
    return saveChain;
  }
  function scheduleSave() {
    if (projectReadOnly()) return;
    if (!state.project) return;
    updateProjectFromInputs();
    renderRevisionSummary();
    $("save-state").textContent = "변경 사항 있음";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => saveProject().then(refreshRevisions).catch(showError), 650);
  }
  async function validate() {
    if (!state.project) return null;
    const result = await api("/api/validate", { method: "POST", body: { assignments: state.project.assignments } });
    return result;
  }

  function renderLibraries() {
    $("library-count").textContent = state.libraries.length;
    if (!state.libraries.length) {
      $("library-list").innerHTML = '<p class="empty-libraries">추가 라이브러리 없이 기본 기능을 사용할 수 있습니다.<br>전용 센서나 디스플레이 드라이버가 필요할 때만 아래에서 추가하세요.</p>';
      return;
    }
    $("library-list").innerHTML = state.libraries.map((library) => {
      const checked = state.project.library_ids.includes(library.id);
      const architecture = Array.isArray(library.architectures) ? library.architectures.join(", ") : library.architectures || "미확인";
      const publicHeaders = (library.headers || []).map(h => h.replace(/^src\//, ""));
      const headers = publicHeaders.slice(0, 3).join(", ") + (publicHeaders.length > 3 ? ` 외 ${publicHeaders.length - 3}개` : "");
      const statuses = { imported: "가져오기 완료", compiled: "빌드 확인", verified: "실기 확인", build_verified: "빌드 확인", hardware_verified: "실기 확인" };
      return `<label class="library-item"><input type="checkbox" data-library="${esc(library.id)}" ${checked ? "checked" : ""}><div><strong>${esc(library.name)}<span class="library-version">${esc(library.version || "")}</span></strong><p>${esc(statuses[library.status] || library.status || "가져오기 완료")} · ${esc(architecture)}</p>${headers ? `<p>${esc(headers)}</p>` : ""}${library.compatibility === "not_declared" ? `<p class="library-warning">${esc(library.target_architecture)} 지원을 선언하지 않은 라이브러리</p>` : ""}${library.resource_status !== "verified" ? '<p class="library-warning">내부 핀·타이머 사용은 미확인</p>' : ""}</div></label>`;
    }).join("");
    $("library-list").querySelectorAll("input[data-library]").forEach((input) => input.addEventListener("change", () => {
      const selected = new Set(state.project.library_ids);
      input.checked ? selected.add(input.dataset.library) : selected.delete(input.dataset.library);
      state.project.library_ids = [...selected];
      scheduleSave();
    }));
    lockNewControls($("library-list"));
  }
  async function refreshLibraries() {
    const data = await api("/api/libraries");
    state.libraries = Array.isArray(data) ? data : data.libraries || [];
    renderLibraries();
  }
  async function importLibrary(kind) {
    if (state.busy || projectReadOnly()) return;
    const file = $("library-file").files[0];
    const path = $("library-path").value.trim();
    if (kind === "zip" && !file) return toast("가져올 ZIP 파일을 먼저 선택하세요.");
    if (kind === "path" && !path) return toast("라이브러리 폴더의 전체 경로를 입력하세요.");
    clearError(); setBusy(true); $("library-status").textContent = "라이브러리 파일을 확인하고 있습니다…";
    try {
      let result;
      if (kind === "zip") {
        const form = new FormData(); form.append("file", file);
        result = await api("/api/libraries/import", { method: "POST", body: form });
      } else result = await api("/api/libraries/import-path", { method: "POST", body: { path } });
      const library = result.library || result;
      if (library.id && !state.project.library_ids.includes(library.id)) state.project.library_ids.push(library.id);
      await refreshLibraries(); await saveProject(); await refreshWorkspace(); await refreshCodeIndex();
      $("library-status").textContent = `${library.name || "라이브러리"} 추가 완료. 코드 생성에 사용할 라이브러리를 선택해 주세요.`;
      if (kind === "zip") $("library-file").value = "";
    } catch (error) { $("library-status").textContent = "가져오지 못했습니다."; showError(error); }
    finally { setBusy(false); }
  }

  function updateEditorLines() {
    const lines = $("code-editor").value.split("\n").length;
    $("line-count").textContent = `${lines}줄`;
    $("line-numbers").textContent = Array.from({length: lines}, (_, i) => i + 1).join("\n");
    $("line-numbers").scrollTop = $("code-editor").scrollTop;
    highlightCode();
    scheduleChanges();
  }
  function metricValue(metrics, ...keys) {
    for (const key of keys) if (metrics[key] !== undefined && metrics[key] !== null) return metrics[key];
    return null;
  }
  function preparePipelineMetrics() {
    const list = document.querySelector(".measurements");
    for (const [id, label] of [["metric-pipeline", "생성·검증 전체"], ["metric-attempts", "생성 시도"]]) {
      if ($(id)) continue;
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const value = document.createElement("dd");
      term.textContent = label; value.id = id; value.textContent = "미측정";
      row.append(term, value); list.append(row);
    }
    document.querySelector(".measurement-section h3").textContent = "생성·검증 측정값";
    $("metric-ttft").previousElementSibling.textContent = "생성 첫 응답";
    $("metric-duration").previousElementSibling.textContent = "모델 생성";
    document.querySelector(".measurement-note").textContent = "모델 생성 지표는 최종 시도에서 측정하며 준비·컴파일 시간을 제외합니다. 생성·검증 전체에는 모델 준비와 자동 수정, 컴파일이 포함됩니다. VRAM은 장치 전체 사용량입니다.";
  }
  function renderMetrics(metrics = {}, pipeline = {}) {
    state.lastMetrics = Object.keys(metrics).length ? { metrics, pipeline } : null;
    const timings = metrics.timings || {};
    const merged = { ...timings, ...metrics };
    $("metric-ttft").textContent = seconds(metricValue(merged, "ttft_seconds", "time_to_first_token_s", "first_token_seconds", "ttft_s", "ttft"));
    const speed = metricValue(merged, "tokens_per_second", "tokens_per_sec", "generation_tokens_per_second", "generation_tps", "predicted_per_second");
    $("metric-speed").textContent = finite(speed) ? `${Number(speed).toFixed(1)} 토큰/초` : "미측정";
    $("metric-duration").textContent = seconds(metricValue(merged, "total_seconds", "elapsed_seconds", "generation_seconds", "duration_seconds", "elapsed_s"));
    const tokens = metricValue(merged, "completion_tokens", "output_tokens", "tokens_generated", "generated_tokens", "predicted_n");
    $("metric-tokens").textContent = finite(tokens) ? `${Number(tokens).toLocaleString()}개` : "미측정";
    $("metric-load").textContent = seconds(metricValue(merged, "model_load_seconds"));
    const peak = metricValue(merged, "gpu_peak_total_mib");
    $("metric-vram").textContent = finite(peak) ? `${(Number(peak) / 1024).toFixed(2)} GiB` : "미측정";
    $("metric-pipeline").textContent = seconds(pipeline.pipeline_seconds ?? merged.request_total_seconds);
    $("metric-attempts").textContent = Array.isArray(pipeline.attempts) && pipeline.attempts.length ? `${pipeline.attempts.length}회` : "미측정";
    $("compact-metrics").hidden = !Object.keys(metrics).length;
    $("compact-duration").textContent = `검증 ${seconds(pipeline.pipeline_seconds ?? merged.request_total_seconds)}`;
    $("compact-speed").textContent = finite(speed) ? `${Number(speed).toFixed(1)} 토큰/초` : "";
  }

  async function generate(options = {}) {
    if (state.busy || !state.project) return;
    const commandPrompt = (options.prompt ?? $("prompt").value).trim();
    if (!options.organization_id && await runConversationCommand(commandPrompt)) return;
    if (projectReadOnly()) return toast(archiveReason());
    const availability = generationAvailability();
    if (!availability.available) {
      renderHardwareSupport();
      if (availability.needsDownload) return modelLibrary.open();
      return toast(availability.message);
    }
    const uploadChoice = { mode: $("upload-mode").value, port: state.portExplicit ? $("port-select").value || null : null };
    if (uploadChoice.mode === "auto" && !uploadChoice.port) { renderUploadMode(); $("port-select").focus(); return toast("자동 업로드하려면 연결된 보드의 포트를 직접 선택하세요."); }
    if (uploadChoice.mode === "auto" && unnamedSketch() && !await saveCurrentSketch()) return;
    const prompt = (options.prompt ?? $("prompt").value).trim();
    if (!prompt) { $("prompt").focus(); return toast("원하는 동작을 입력하세요."); }
    const mode = options.organization_id ? "patch" : $("edit-scope").value === "whole" ? "whole" : "patch";
    let scope;
    try { scope = mode === "patch" && !options.organization_id ? selectedScope() : undefined; }
    catch (error) { showError(error); return; }
    const previousPath = state.activePath;
    clearError(); captureDraft(); state.generationMode = mode; setBusy(true, "generate"); renderMetrics();
    showPatchPanel(false);
    setGenerationState("파일과 핀 설정을 확인하고 요청을 준비합니다…", "working");
    let previousCode = state.project.code, received = false, completed = false, accepted = false, currentAttempt = 1, finalEvent = null;
    try {
      await saveOpenFiles();
      await refreshCodeIndex();
      if (scope?.symbol && !state.codeIndex.files.find((file) => file.path === scope.file)?.symbols.some((symbol) => symbol.id === scope.symbol)) throw new Error("저장한 파일의 함수 구성이 달라졌습니다. 수정할 함수를 다시 선택해 주세요.");
      if (mode === "whole") { await openFile(state.entrypoint, true); previousCode = $("code-editor").value; }
      await saveProject(); showHistory(false); startChat(prompt);
      if (mode === "patch") beginPatch();
      const response = await fetch("/api/generate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt, model: $("model-select").value, comment_language: commentLanguage(), mode, ...(scope ? { scope } : {}), ...(options.organization_id ? { organization_id:options.organization_id } : {}), validate_compile: true, auto_repair: true, upload: uploadChoice }) });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        const error = new Error(errorText(data, response.status));
        error.requestRecorded = data.detail?.request_recorded === true;
        throw error;
      }
      $("prompt").value = "";
      if (!response.body) throw new Error("응답을 읽을 수 없습니다. 브라우저를 새로고침한 뒤 다시 시도하세요.");
      const reader = response.body.getReader(); const decoder = new TextDecoder(); let pending = "";
      function handleLine(line) {
        if (!line.trim()) return;
        const event = JSON.parse(line);
        if (event.type === "status") {
          if (event.stage === "compile" || event.stage === "upload") {
            if (uploadChoice.mode === "auto") window.studioConsole.beginUpload();
            else window.studioConsole.showOutput();
            $("build-state").textContent = event.stage === "upload" ? "업로드 중…" : "컴파일 중…";
            $("build-log").textContent = event.message;
            $("build-log").classList.remove("failed"); $("build-summary").hidden = true;
          }
          setGenerationState(event.message || "요청을 처리하고 있습니다…", "working");
        }
        else if (event.type === "recovery") {
          state.pendingChat?.querySelector(".agent-recovery")?.remove();
          state.pendingChat?.append(recoveryNode(event.recovery || {}));
          setGenerationState(event.message || "작업을 나눠 다시 확인합니다…", "working");
        }
        else if (event.type === "plan") receivePlan(event.plan || event);
        else if (event.type === "patch") receivePatchResult(event);
        else if (event.type === "reset") {
          $("generate-button").querySelector("span:last-child").textContent = "다시 작성 중…";
          currentAttempt = finite(event.attempt) ? Number(event.attempt) : currentAttempt + 1; received = false;
          if (mode === "patch") {
            const plan = state.patch?.plan; beginPatch(); state.patch.plan = plan;
            state.pendingChat?.querySelector(".change-summary")?.remove();
            $("diff-file").replaceChildren();
            $("patch-draft").textContent = "검사 결과를 반영해 수정 초안을 다시 작성합니다.";
          }
          else {
            state.patch = null; state.pendingChat?.querySelector(".change-summary")?.remove(); showPatchPanel(false);
            $("patch-checks").replaceChildren(); $("patch-diff").textContent = ""; $("diff-file").replaceChildren();
            $("code-editor").value = ""; updateEditorLines();
          }
          $("metric-attempts").textContent = `${currentAttempt}회 진행 중`;
          setGenerationState(event.message || `${currentAttempt}차 시도: 검사 결과를 반영합니다.`, "working");
        } else if (event.type === "token") {
          if (mode === "patch") {
            appendPatchToken(event.text || "");
            $("stream-state").textContent = "원본 유지 · 수정 초안 작성 중";
          } else {
            if (!received) { $("code-editor").value = ""; received = true; }
            $("code-editor").value += event.text || ""; updateEditorLines();
            if ($("follow-stream").checked) $("code-editor").scrollTop = $("code-editor").scrollHeight;
            syncEditorScroll(); $("stream-state").textContent = `${$("code-editor").value.length.toLocaleString()}자 수신 · ${currentAttempt}차 시도`;
          }
          setGenerationState(mode === "patch" ? "필요한 부분의 수정 초안을 작성하고 있습니다…" : "주 파일 전체를 작성하고 있습니다…", "working");
        } else if (event.type === "done") {
          if (mode === "patch" && event.mode !== "patch") throw new Error("부분 수정 결과 형식을 확인할 수 없습니다. 전체 코드로 자동 전환하지 않았습니다.");
          completed = true; finalEvent = event; renderMetrics(event.metrics || {}, event);
          if (event.memory) renderProjectMemory(event.memory);
          if (event.build) renderBuild(event.build, "compile");
          if (event.upload?.attempted) renderBuild(event.upload, "upload");
          accepted = event.saved === true && event.validation?.valid !== false && event.build?.success !== false;
          if (mode === "patch") receivePatchResult(event, true);
          else renderPendingSummary(event, "final");
          if (accepted) {
            if (mode === "whole" && typeof event.code === "string") { $("code-editor").value = event.code; updateEditorLines(); }
            const notices = [...(event.validation?.warnings || []).map((warning) => warning.message || warning.code), ...(Array.isArray(event.warnings) ? event.warnings : [])].filter(Boolean);
            const outcome = mode === "patch" ? "수정한 파일을 저장했습니다. 변경 비교와 검사 결과를 확인하세요." : "주 파일 작성과 검증을 완료했습니다.";
            setGenerationState(`${outcome}${event.upload ? ` ${uploadResultText(event.upload, true)}.` : ""}${notices.length ? ` 확인 사항: ${notices.join(" / ")}` : ""}`);
          } else {
            $("prompt").value = prompt;
            if (mode === "whole") { $("code-editor").value = previousCode; updateEditorLines(); }
            const reason = (event.validation?.errors || []).map((error) => error.message || error.code).join(" / ") || event.message || "검사를 통과하지 못했습니다. 수정 초안을 저장하지 않았습니다.";
            setGenerationState(reason, "failed"); showError(reason);
          }
        } else if (event.type === "error") {
          if (mode === "patch") receivePatchResult({ ...event, saved: false }, true);
          else renderPendingSummary({ ...event, saved: false }, "final");
          if (event.build) renderBuild(event.build, "compile");
          const failure = new Error(event.message || event.error || "수정 요청을 처리하지 못했습니다.");
          failure.needsInput = event.needs_input === true;
          throw failure;
        }
      }
      try {
        while (true) {
          const { value, done } = await reader.read(); if (done) break;
          pending += decoder.decode(value, { stream: true }); const lines = pending.split("\n"); pending = lines.pop(); lines.forEach(handleLine);
        }
        pending += decoder.decode(); if (pending.trim()) handleLine(pending);
      } finally { reader.releaseLock(); }
      if (!completed) throw new Error("수정이 완료되기 전에 연결이 종료되었습니다. 요청을 다시 확인해 주세요.");
      if (accepted) {
        const previousLibraryIds = JSON.stringify(state.project.library_ids);
        if (mode === "patch") await syncPatchedFiles(finalEvent, previousPath);
        else { await syncMainFile($("code-editor").value); await refreshCodeIndex(); }
        if (previousLibraryIds !== JSON.stringify(state.project.library_ids)) await refreshLibraries();
        await saveProject();
      }
      await refreshRevisions(); await refreshChat(); await refreshStatus();
      if (accepted) await refreshOrganization().catch(() => {});
    } catch (error) {
      if (!accepted) $("prompt").value = prompt;
      if (!completed && mode === "whole") { $("code-editor").value = previousCode; updateEditorLines(); }
      if (mode === "patch" && !accepted) $("patch-state").textContent = "저장하지 않음 · 원본 유지";
      if (mode === "patch" && !accepted && state.patch?.result?.change_summary) renderPendingSummary({ ...state.patch.result, saved: false, change_summary: { ...state.patch.result.change_summary, applied: false, status: "not_applied" } }, "final");
      if (error.requestRecorded) {
        state.pendingChat = null; showPatchPanel(false);
        await refreshChat();
        setGenerationState("핀 안내를 확인하고 대화로 요청을 수정해 주세요.");
      } else if (error.needsInput) {
        $("prompt").value = ""; state.pendingChat = null;
        await refreshChat();
        setGenerationState("추가 설명이나 직접 보완한 코드를 바탕으로 이어서 진행할 수 있습니다.");
      } else { setGenerationState(error.message, "failed"); showError(error); }
    } finally {
      window.studioConsole.endUpload(finalEvent?.upload?.status === "uploaded");
      state.pendingChat = null; state.generationMode = null; setBusy(false);
    }
  }

  function showBuildLog(message, rawOutput, fallback) {
    const log = $("build-log");
    log.textContent = message || (rawOutput ? "" : fallback);
    if (rawOutput) {
      const output = document.createElement("span");
      output.translate = false;
      output.textContent = rawOutput;
      if (message) log.append("\n\n");
      log.append(output);
    }
  }
  function renderBuild(result, action) {
    window.studioConsole.showOutput();
    const success = Boolean(result.success);
    $("build-state").textContent = `${success ? (action === "upload" ? "업로드 완료" : "컴파일 성공") : (action === "upload" ? "업로드 실패" : "컴파일 실패")}${finite(result.elapsed_seconds) ? ` · ${Number(result.elapsed_seconds).toFixed(2)}초` : ""}`;
    showBuildLog("", [result.stdout, result.stderr].filter(Boolean).join("\n"), result.message || (success ? "작업이 완료되었습니다." : "자세한 오류 기록이 없습니다."));
    $("build-log").classList.toggle("failed", !success);
    const fields = [];
    if (finite(result.flash_bytes)) fields.push(`Flash ${bytes(result.flash_bytes)}${finite(result.flash_max) ? ` / ${bytes(result.flash_max)}` : ""}`);
    if (finite(result.ram_bytes)) fields.push(`정적 RAM ${bytes(result.ram_bytes)}${finite(result.ram_max) ? ` / ${bytes(result.ram_max)}` : ""}`);
    $("build-summary").hidden = !fields.length;
    $("build-summary").className = `build-summary${success ? "" : " failed"}`;
    $("build-summary").innerHTML = fields.map((f) => `<span>${esc(f)}</span>`).join("");
  }
  async function compile() {
    if (projectReadOnly()) return toast(archiveReason());
    if (state.busy || !state.project) return;
    captureDraft();
    const main = state.files.get(state.entrypoint);
    if (!(main?.draft ?? state.project.code).trim()) return toast(`먼저 ${state.entrypoint}를 작성하거나 생성하세요.`);
    clearError(); setBusy(true, "compile");
    window.studioConsole.showOutput();
    $("build-state").textContent = "핀 설정과 코드를 검사하는 중…";
    $("build-log").textContent = "컴파일을 준비하고 있습니다. 최초 빌드는 시간이 더 걸릴 수 있습니다.";
    $("build-log").classList.remove("failed"); $("build-summary").hidden = true;
    try {
      await saveOpenFiles();
      const validation = await validate();
      if (state.project.framework !== "arduino" && !validation.valid) throw new Error((validation.errors || []).map((error) => error.message || error.code).join(" / ") + " 올바른 GPIO와 장치 이름을 대화로 알려 주세요.");
      await saveProject();
      renderBuild(await api("/api/compile", { method: "POST", body: {} }), "compile");
    } catch (error) { $("build-state").textContent = "컴파일하지 못했습니다."; $("build-log").textContent = error.message; $("build-log").classList.add("failed"); showError(error); }
    finally { setBusy(false); }
  }
  async function selectBoard(board) {
    if (state.busy || projectReadOnly()) return renderFrameworkLabel();
    clearError(); captureDraft(); clearTimeout(saveTimer); setBusy(true, "board");
    try {
      await saveChain; await saveOpenFiles(); await saveProject(); await refreshRevisions();
      const result = await api("/api/project/board", {method:"POST", body:{board,expected_workspace_revision:state.revisions.workspace_revision}});
      await reloadRestoredProject(result.project);
      $("build-state").textContent = "보드 선택 변경 · 다시 컴파일 필요";
      $("build-log").textContent = result.message || "선택한 보드로 컴파일하세요.";
      toast(result.message || "보드를 선택했습니다.");
    } catch(error) { showError(error); }
    finally { setBusy(false); renderFrameworkLabel(); }
  }
  async function detectBoard() {
    const port=$("port-select").value;
    if (!port) return toast("확인할 보드의 포트를 먼저 선택하세요.");
    if (state.busy) return;
    clearError(); setBusy(true,"board-detect");
    try {
      const result=await api("/api/board/detect",{method:"POST",body:{port}});
      if (!result.success) throw new Error(result.message);
      $("build-state").textContent = `${port} · ${result.chip} · ${result.flash_mb}MB`;
      $("build-log").textContent = `연결된 보드는 ${result.chip}입니다. 상단 보드 선택과 일치하는지 확인하세요. 확인 과정에서 보드가 재시작되며 펌웨어는 변경하지 않습니다.`;
      $("build-log").classList.remove("failed");
      toast(`${result.chip} · ${result.flash_mb}MB 확인. 상단에서 보드 종류를 선택하세요.`);
    } catch(error) { showError(error); }
    finally {setBusy(false);}
  }
  async function upload() {
    if (projectReadOnly()) return toast(archiveReason());
    if (state.busy || !state.project) return;
    const port = $("port-select").value;
    if (!port) return toast("보드를 연결하고 포트를 선택하세요.");
    if (!await saveCurrentSketch()) return;
    captureDraft(); clearError(); setBusy(true, "upload"); $("build-state").textContent = `${port}에 업로드하는 중…`;
    window.studioConsole.beginUpload();
    $("build-log").textContent = "업로드할 스케치를 컴파일하고 있습니다.";
    $("build-log").classList.remove("failed"); $("build-summary").hidden = true;
    let uploaded = false;
    try {
      await saveOpenFiles();
      await saveProject();
      const compiled = await api("/api/compile", { method: "POST", body: {} });
      if (!compiled.success) { renderBuild(compiled, "compile"); return; }
      $("build-log").textContent = `${port}에 업로드하고 있습니다.`;
      const result = await api("/api/upload", { method: "POST", body: { port } });
      renderBuild(result, "upload");
      uploaded = result.success === true;
    } catch (error) { $("build-state").textContent = "업로드하지 못했습니다."; $("build-log").textContent = error.message; $("build-log").classList.add("failed"); showError(error); }
    finally { window.studioConsole.endUpload(uploaded); setBusy(false); }
  }
  function renderPorts(ports) {
    state.ports = ports || [];
    if (state.busy) return;
    const previous = state.portExplicit ? $("port-select").value : "";
    $("port-select").innerHTML = `<option value="">${state.ports.length ? "업로드 포트를 선택하세요" : "연결된 보드 없음"}</option>` + state.ports.map((port) => {
      const address = port.address || port.port || port.device || "";
      return `<option value="${esc(address)}">${esc(address)}${port.label && port.label !== address ? ` · ${esc(port.label)}` : ""}</option>`;
    }).join("");
    if ([...$("port-select").options].some((o) => o.value === previous)) $("port-select").value = previous;
    else { state.portExplicit = false; $("port-select").value = ""; }
    if (!$("port-select").value) { state.portExplicit = false; $("upload-mode").value = "manual"; }
    $("connection-state").textContent = state.ports.length ? `연결 포트 ${state.ports.length}개` : "보드 미연결 · 컴파일 가능";
    $("connection-dot").classList.toggle("connected", state.ports.length > 0);
    $("upload-button").disabled = state.busy || projectReadOnly() || !$("port-select").value;
    renderUploadMode();
    document.dispatchEvent(new Event("studio:ports-updated"));
  }
  function renderUploadMode() {
    const selected = state.portExplicit && Boolean($("port-select").value);
    $("upload-mode-auto").disabled = !selected || projectReadOnly();
    $("upload-mode").disabled = state.busy || projectReadOnly();
    $("upload-mode").title = selected ? "이번 생성 요청의 업로드 방식" : "자동 업로드하려면 포트를 직접 선택하세요.";
    $("upload-policy").textContent = $("upload-mode").value === "auto" ? `검사 통과 후 ${$("port-select").value} 보드에 업로드합니다.` : selected ? "수동 업로드 · 코드 저장 후 상단 업로드 버튼을 누르세요." : "수동 업로드 · 자동 업로드하려면 포트를 직접 선택하세요.";
    $("upload-policy").classList.toggle("automatic", $("upload-mode").value === "auto");
    $("upload-button").disabled = state.busy || projectReadOnly() || !selected;
    syncMenuState();
  }
  function setTheme(theme) {
    const selected = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = selected; $("theme-select").value = selected;
    try { localStorage.setItem("hardware-studio-theme", selected); } catch { /* Storage may be disabled; the current window still changes theme. */ }
    syncMenuState();
  }
  function projectReadOnly() { return state.project?.read_only === true || state.project?.legacy_read_only === true; }
  function archiveReason() { return state.project?.read_only_reason || "이전 형식의 프로젝트를 원본 그대로 보관하고 있습니다. 새 Arduino 프로젝트를 시작하면 편집과 생성을 사용할 수 있습니다."; }
  function applyProjectAccess() {
    const archived = projectReadOnly(), locked = state.busy || archived;
    $("project-archive-notice").hidden = !archived;
    $("project-archive-reason").textContent = archived ? archiveReason() : "";
    $("archive-start-button").disabled = state.busy || !state.project;
    $("project-start-button").disabled = state.busy || !state.project;
    $("confirm-project-start").disabled = state.busy || !state.project;
    $("cancel-project-start").disabled = state.busy;
    $("comment-language").disabled = state.busy;
    for (const id of ["new-file-button", "compile-button", "model-select", "edit-scope", "symbol-select", "port-select", "library-file", "library-path", "import-zip", "import-path"]) $(id).disabled = locked || !state.project;
    document.querySelectorAll("#assignments input, #assignments select, #assignments button, #library-list input").forEach((element) => { element.disabled = locked; });
    $("code-editor").readOnly = locked || state.fileLoading || Boolean(state.files.get(state.activePath)?.read_only);
    $("save-code").disabled = locked || state.fileLoading || Boolean(state.files.get(state.activePath)?.read_only);
    $("prompt").disabled = state.busy || !state.project;
    document.querySelectorAll(".recent-project").forEach(button=>{button.disabled=state.busy || button.dataset.current==="true";});
    if (archived) { $("save-state").textContent = "원본 보관 · 읽기 전용"; if (!state.busy) $("generation-state").textContent = "보관한 프로젝트입니다. 새 Arduino 프로젝트에서 작성할 수 있습니다."; }
    $("prompt").placeholder = archived ? "복원할 대화 버전을 말씀해 주세요…" : "만들거나 수정할 동작을 입력하세요…";
    renderUploadMode();
  }
  function renderFrameworkLabel() {
    $("project-title").textContent = sketchTitle();
    document.title = `${sketchTitle()} — SingSingAI Studio`;
    window.renderBoardChoices?.(state.project?.board, state.project?.framework);
    $("board-select").value = state.project?.board || "arduino-uno-r3";
    $("board-select").disabled = state.busy || projectReadOnly();
    $("framework-label").hidden = !projectReadOnly();
    $("framework-label").textContent = projectReadOnly() ? "보관한 프로젝트" : "";
    $("framework-label").title = projectReadOnly() ? archiveReason() : "";
    renderToolchainStatus(state.status); applyProjectAccess(); aiConnection?.render();
  }
  function renderToolchainStatus(status) {
    const toolchain = status?.[state.project?.framework || "arduino"];
    const needsAttention = toolchain && toolchain.available !== true && toolchain.ready !== true;
    $("arduino-version").hidden = !needsAttention;
    $("arduino-version").textContent = needsAttention ? "컴파일 환경 확인 필요" : "";
    $("arduino-version").title = toolchain?.setup_error || "";
  }
  async function refreshPorts() {
    const data = await api("/api/ports");
    renderPorts(Array.isArray(data) ? data : data.ports || []);
  }
  function generationAvailability() {
    const connection = state.status?.ai_connection || state.aiConnection;
    if (connection?.mode === "api") return { available: Boolean(connection.configured), message: connection.configured ? `API · ${connection.api_model}` : "AI 설정에서 API 주소와 모델을 저장하세요." };
    if (state.hardwareCheck === "pending") return { available: false, message: "GPU와 모델 상태를 확인하고 있습니다." };
    if (state.hardwareCheck !== "verified") return { available: false, message: state.hardwareError || "GPU 상태를 확인하지 못했습니다. 재확인해 주세요." };
    const hardware = state.status.hardware;
    if (hardware.status !== "supported") return { available: false, message: hardware.message || "지원되는 NVIDIA CUDA GPU를 확인하지 못했습니다." };
    if (!hardware.runtime_available) return { available: false, message: "로컬 AI 실행기가 준비되지 않았습니다. Studio를 다시 열어 설치를 재시도하세요." };
    const selection = $("model-select").value || state.project?.model || "auto";
    const model = state.status.models.find((item) => item.id === (selection === "auto" ? hardware.auto_model : selection));
    if (!model) return { available: false, needsDownload: selection === "auto" && state.status.models.some((m) => m.supported && !m.downloaded), message: selection === "auto" ? hardware.automatic_message || "모델 보관함에서 사용할 모델을 다운로드하세요." : "선택한 모델의 상태를 확인하지 못했습니다." };
    if (model.available !== true || hardware.generation_available !== true) return { available: false, model, needsDownload: model.supported && !model.downloaded, message: model.reason || hardware.automatic_message || "선택한 모델을 사용할 수 없습니다." };
    return { available: true, model, message: selection === "auto" ? hardware.automatic_message || `${model.name}을 자동으로 사용합니다.` : `${model.name} · 수동 선택` };
  }
  function renderHardwareSupport() {
    const hardware = state.status?.hardware;
    const apiMode = (state.status?.ai_connection || state.aiConnection)?.mode === "api";
    const verified = state.hardwareCheck === "verified";
    const pending = state.hardwareCheck === "pending";
    const availability = generationAvailability();
    const gpu = verified ? hardware?.selected_gpu : null;
    const cpu = verified && (hardware?.cpu_default || state.status?.model?.backend === "CPU");
    const gpuText = cpu ? "CPU · 로컬 AI" : gpu ? `${gpu.name} · VRAM ${(Number(gpu.total_mib) / 1024).toFixed(1)} GiB` : pending ? "GPU 확인 중…" : verified ? "지원 GPU 확인 필요" : "GPU 상태 확인 실패";
    $("gpu-support-summary").textContent = gpuText;
    $("gpu-support-summary").title = gpuText;
    const recommended = verified && state.status.models.find((model) => model.id === hardware.recommended_model);
    $("gpu-recommendation").textContent = recommended ? `권장 ${recommended.size_label || recommended.name}` : "";
    $("gpu-support-row").dataset.status = pending ? "pending" : availability.available ? "ready" : "blocked";
    $("gpu-recheck").disabled = pending || state.busy;
    $("gpu-dialog-recheck").disabled = pending || state.busy;
    $("gpu-recheck").textContent = pending ? "확인 중" : "재확인";
    $("generate-button").disabled = state.busy || !state.project;
    $("generate-button").title = projectReadOnly() ? archiveReason() : availability.available ? (apiMode ? "선택한 API로 코드 생성" : "로컬 모델로 코드 생성") : availability.message;
    $("model-availability").textContent = availability.message;
    $("model-availability").classList.toggle("blocked", !availability.available && !pending);
    $("model-quality-note").hidden = availability.model?.id !== "qwen1_5b" && $("model-select").value !== "qwen1_5b";
    const blocked = !availability.available && !pending;
    $("model-availability").hidden = blocked;
    $("gpu-support-banner").hidden = !blocked;
    $("gpu-support-reason").textContent = availability.message;
    $("gpu-name").textContent = cpu ? "CPU · 로컬 AI" : gpu?.name || (pending ? "GPU 확인 중" : "GPU 상태 확인 필요");
    $("gpu-memory").textContent = finite(gpu?.used_mib) && finite(gpu?.total_mib) ? `VRAM ${(gpu.used_mib / 1024).toFixed(2)} / ${(gpu.total_mib / 1024).toFixed(2)} GiB` : "";
    const loaded = state.status?.model;
    aiConnection?.render();
    $("model-state").textContent = verified && loaded?.ready ? `${loaded.name || loaded.loaded_model || "로컬 모델"} 준비됨` : availability.available ? (apiMode ? "선택한 API 서버에서 생성합니다." : "요청 시 모델을 준비합니다.") : "AI 생성 대기";
    $("model-state").classList.toggle("ready", verified && Boolean(loaded?.ready));
    const requiresNotice = !apiMode && !pending && (!verified || hardware.status === "unsupported" || hardware.status === "unavailable");
    if (requiresNotice) {
      $("gpu-dialog-reason").textContent = availability.message;
      if (!state.hardwareNoticeShown) { state.hardwareNoticeShown = true; $("gpu-support-dialog").showModal(); }
    } else if ((verified || apiMode) && $("gpu-support-dialog").open) $("gpu-support-dialog").close();
  }
  async function refreshStatus() {
    if (state.statusRequest) return state.statusRequest;
    state.hardwareCheck = "pending"; renderHardwareSupport();
    state.statusRequest = (async () => {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 12000);
      try {
        const status = await api("/api/status", { signal: controller.signal });
        if (!status.hardware || !["supported", "unsupported", "unavailable"].includes(status.hardware.status) || !Array.isArray(status.models)) throw new Error("GPU 지원 정보가 응답에 없습니다. 앱을 다시 시작한 뒤 재확인해 주세요.");
        state.status = status; state.aiConnection = status.ai_connection; state.hardwareCheck = "verified"; state.hardwareError = "";
        const selected = $("model-select").value || state.project?.model || "auto";
        $("model-select").innerHTML = `<option value="auto">자동 (권장)</option>` + status.models.map((model) => `<option value="${esc(model.id)}">${esc(model.name)} · ${model.supported !== true ? "GPU 미지원" : !model.downloaded ? "설치 필요" : model.available ? "사용 가능" : "준비 필요"}${model.recommended ? " · 권장" : ""}</option>`).join("");
        if (selected !== "auto" && !status.models.some((model) => model.id === selected)) $("model-select").add(new Option(`${selected} · 상태 확인 불가`, selected));
        $("model-select").value = selected;
        renderToolchainStatus(status);
        if (Array.isArray(status.ports)) renderPorts(status.ports);
      } catch (error) {
        state.hardwareCheck = "error";
        state.hardwareError = controller.signal.aborted ? "GPU 상태 확인 시간이 초과되었습니다. 로컬 서버를 확인한 뒤 재확인해 주세요." : `GPU 상태를 확인하지 못했습니다. ${error.message}`;
      } finally { clearTimeout(timeout); state.statusRequest = null; renderHardwareSupport(); }
    })();
    return state.statusRequest;
  }

  function recordTable(records) {
    const displayKeys = ["phase", "model", "model_id", "name", "case", "task", "repeat", "success", "compile_success", "attempt_count", "ttft_seconds", "tokens_per_second", "elapsed_seconds", "total_seconds", "pipeline_seconds", "flash_bytes", "ram_bytes"];
    const labels = { phase: "단계", model: "모델", model_id: "모델", name: "이름", case: "과제", task: "과제", repeat: "반복", success: "성공", compile_success: "컴파일", attempt_count: "시도", ttft_seconds: "생성 첫 응답 (초)", tokens_per_second: "토큰/초", elapsed_seconds: "소요 (초)", total_seconds: "모델 생성 (초)", pipeline_seconds: "생성·검증 전체 (초)", flash_bytes: "Flash (바이트)", ram_bytes: "RAM (바이트)" };
    const flat = records.map((r) => {
      const finalAttempt = r.attempts?.at(-1);
      const build = r.compile || r.build || finalAttempt?.build;
      return { ...r, ...(r.metrics || finalAttempt?.metrics || {}), ...(build ? { compile_success: build.success } : {}), ...(r.attempts?.length ? { attempt_count: r.attempts.length } : {}) };
    });
    const keys = displayKeys.filter((k) => flat.some((r) => r[k] !== undefined));
    if (!keys.length) return "";
    return `<div class="benchmark-table-wrap"><table class="benchmark-table"><thead><tr>${keys.map((k) => `<th>${esc(labels[k])}</th>`).join("")}</tr></thead><tbody>${flat.map((r) => `<tr>${keys.map((k) => `<td>${esc(r[k] === true ? "성공" : r[k] === false ? "실패" : typeof r[k] === "number" && !Number.isInteger(r[k]) ? r[k].toFixed(2) : r[k] ?? "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  async function showBenchmarks() {
    $("benchmark-dialog").showModal();
    $("benchmark-content").innerHTML = '<p class="supporting">저장된 성능 기록을 불러오고 있습니다…</p>';
    try {
      const data = await api("/api/benchmarks");
      const source = data.reports || data;
      const entries = Array.isArray(source) ? [["측정 결과", source]] : Object.entries(source || {});
      const sections = [];
      if (data.hardware_note) sections.push(`<section class="benchmark-section"><p>${esc(data.hardware_note)}</p></section>`);
      for (const [name, value] of entries) {
        if (value == null) continue;
        const records = Array.isArray(value) ? value : value.results || value.records || value.runs || value.tests;
        if (Array.isArray(records) && records.length) sections.push(`<section class="benchmark-section"><h3>${esc(name)}</h3>${recordTable(records)}<details class="benchmark-details"><summary>전체 측정 기록 보기</summary><pre class="benchmark-json">${esc(JSON.stringify(value, null, 2))}</pre></details></section>`);
        else if (typeof value === "object" && Object.keys(value).length) sections.push(`<section class="benchmark-section"><h3>${esc(name)}</h3><pre class="benchmark-json">${esc(JSON.stringify(value, null, 2))}</pre></section>`);
        else if (typeof value === "string" || typeof value === "number") sections.push(`<section class="benchmark-section"><h3>${esc(name)}</h3><p>${esc(value)}</p></section>`);
      }
      $("benchmark-content").innerHTML = sections.length ? sections.join("") : '<section class="benchmark-section"><p>아직 저장된 성능 시험 결과가 없습니다. 코드 생성 후 이번 요청의 측정값을 오른쪽에서 확인할 수 있습니다.</p></section>';
    } catch (error) { $("benchmark-content").textContent = error.message; }
  }

  function closeMenus() {
    document.querySelectorAll(".app-menu[open]").forEach((menu) => { menu.open = false; });
  }
  function syncMenuState() {
    document.querySelectorAll(".app-menu-content button").forEach((button) => {
      const target = button.dataset.menuTarget && $(button.dataset.menuTarget);
      button.disabled = state.busy || !state.project || Boolean(target?.disabled);
    });
    const checks = { "menu-show-changes": $("show-changes").checked, "menu-console": !$("console-content").hidden,
      "menu-theme-light": document.documentElement.dataset.theme !== "dark", "menu-theme-dark": document.documentElement.dataset.theme === "dark" };
    Object.entries(checks).forEach(([id, checked]) => $(id).setAttribute("aria-pressed", String(checked)));
  }
  function installMenus() {
    const menus = [...document.querySelectorAll(".app-menubar .app-menu")];
    function openMenu(menu) {
      closeMenus(); syncMenuState(); menu.open = true;
      const panel = menu.querySelector(".app-menu-content"), anchor = menu.querySelector("summary").getBoundingClientRect();
      panel.style.left = `${Math.max(8, Math.min(anchor.left, innerWidth - panel.offsetWidth - 8))}px`;
      panel.style.top = `${anchor.bottom + 6}px`;
      panel.style.maxHeight = `${Math.max(100, innerHeight - anchor.bottom - 14)}px`;
    }
    menus.forEach((menu, index) => {
      const summary = menu.querySelector("summary");
      summary.addEventListener("click", (event) => { event.preventDefault(); menu.open ? closeMenus() : openMenu(menu); });
      menu.addEventListener("click", (event) => { if (event.target.closest("button")) closeMenus(); });
      menu.addEventListener("keydown", (event) => {
        if (event.key === "Escape") { event.preventDefault(); closeMenus(); summary.focus(); return; }
        if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
          event.preventDefault(); const next = menus[(index + (event.key === "ArrowRight" ? 1 : menus.length - 1)) % menus.length];
          openMenu(next); next.querySelector("summary").focus(); return;
        }
        if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
        event.preventDefault(); if (!menu.open) openMenu(menu);
        const items = [...menu.querySelectorAll("button:not(:disabled)")]; if (!items.length) return;
        const current = items.indexOf(document.activeElement);
        const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : current < 0 ? (event.key === "ArrowUp" ? items.length - 1 : 0) : (current + (event.key === "ArrowUp" ? items.length - 1 : 1)) % items.length;
        items[next].focus();
      });
    });
    document.querySelectorAll("[data-menu-target]").forEach((button) => button.addEventListener("click", () => {
      const target = $(button.dataset.menuTarget); if (!state.busy && !target.disabled) target.click();
    }));
    document.addEventListener("click", (event) => { if (!event.target.closest(".app-menu")) closeMenus(); });
    window.addEventListener("resize", closeMenus);
    $("menu-focus-chat").addEventListener("click", () => { showHistory(false); $("prompt").focus(); });
    $("menu-show-changes").addEventListener("click", () => $("show-changes").click());
    $("menu-console").addEventListener("click", () => $("console-toggle").click());
    $("menu-theme-light").addEventListener("click", () => setTheme("light"));
    $("menu-theme-dark").addEventListener("click", () => setTheme("dark"));
    $("menu-libraries").addEventListener("click", () => {
      window.studioShowSidebar("libraries"); $("libraries-panel").scrollIntoView({block:"start"}); $("library-path").focus({preventScroll:true});
    });
  }

  function installEvents() {
    installResizers();
    installMenus();
    $("export-sketch").addEventListener("click", exportSketch);
    $("backup-project").addEventListener("click", () => saveAll(true).catch(showError));
    $("open-sketch").addEventListener("click", () => openSketch());
    $("sketch-file-input").addEventListener("change", () => { const file = $("sketch-file-input").files[0]; if (file) openSketch(file); });
    $("assistant-chat-tab").addEventListener("click", () => showHistory(false));
    $("menu-chat").addEventListener("click", () => { closeMenus(); showHistory(false); });
    $("menu-diff").addEventListener("click", () => { closeMenus(); showCurrentDiff().catch(showError); });
    $("latest-chat").addEventListener("click", () => { $("chat-messages").scrollTop = $("chat-messages").scrollHeight; });
    document.querySelector(".assistant-tabs").addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault(); const open = event.key === "ArrowRight"; showHistory(open);
      $(open ? "history-button" : "assistant-chat-tab").focus();
    });
    $("save-project-file").addEventListener("click", () => saveCurrentSketch());
    $("save-project-as").addEventListener("click", () => saveCurrentSketch(true));
    $("open-project-file").addEventListener("click", () => openProjectDocument().catch(showError));
    $("project-file-input").addEventListener("change", () => { const file = $("project-file-input").files[0]; if (file) openProjectDocument(file).catch(showError); });
    $("show-changes").addEventListener("change", () => { try { localStorage.setItem("hardware-studio-show-changes", String($("show-changes").checked)); } catch {} scheduleChanges(); syncMenuState(); });
    $("current-diff").addEventListener("click", () => showCurrentDiff().catch(showError));
    $("edit-scope").addEventListener("change", renderScope);
    $("change-view-toggle").addEventListener("click", () => showPatchPanel($("patch-panel").hidden));
    $("close-patch").addEventListener("click", () => {
      const details = $("patch-panel").closest(".chat-patch-preview");
      if (details) { details.open = false; details.querySelector("summary").focus(); }
      else showPatchPanel(false);
    });
    $("patch-draft-tab").addEventListener("click", () => showPatchView("draft"));
    $("patch-diff-tab").addEventListener("click", () => showPatchView("diff"));
    $("diff-file").addEventListener("change", renderDiff);
    $("refresh-code-index").addEventListener("click", () => refreshCodeIndex().catch(showError));
    $("history-button").addEventListener("click", async () => { showHistory(true); try { await refreshRevisions(); } catch (error) { showError(error); } });
    $("checkpoint-button").addEventListener("click", createCheckpoint);
    $("refresh-files").addEventListener("click", async () => { try { await refreshWorkspace(); if (state.activePath) await openFile(state.activePath, true); } catch (error) { showError(error); } });
    $("new-file-button").addEventListener("click", () => { $("new-file-dialog").showModal(); $("new-file-path").focus(); $("new-file-path").select(); });
    $("cancel-new-file").addEventListener("click", () => $("new-file-dialog").close());
    $("new-file-form").addEventListener("submit", async (event) => {
      event.preventDefault(); if (projectReadOnly()) return toast(archiveReason()); let filePath = $("new-file-path").value.trim().replaceAll("\\", "/");
      if (!filePath.startsWith("main/")) filePath = "main/" + filePath;
      if (!/\.(ino|cpp|hpp|c|h|txt|md)$/i.test(filePath)) return showError("스케치(.ino), C/C++ 소스·헤더, 문서를 만들 수 있습니다.");
      try {
        await api("/api/files", { method: "POST", body: { path: filePath, content: "" } });
        $("new-file-dialog").close(); await refreshWorkspace(); await openFile(filePath); toast("새 파일을 만들었습니다.");
      } catch (error) { showError(error); }
    });
    $("clear-chat").addEventListener("click", async () => {
      if (state.busy) return;
      try { await api("/api/chat/clear", { method: "POST" }); state.chat = []; state.chatHasMore = false; state.chatBefore = null; renderChat(); await refreshRevisions(); toast("대화를 지웠습니다. 보관한 버전은 버전 기록에 남아 있습니다."); } catch (error) { showError(error); }
    });
    $("clear-build-log").addEventListener("click", () => { $("build-log").textContent = ""; $("build-summary").hidden = true; });
    $("measurement-button").addEventListener("click", showBenchmarks);
    $("import-zip").addEventListener("click", () => importLibrary("zip"));
    $("import-path").addEventListener("click", () => importLibrary("path"));
    $("generate-button").addEventListener("click", generate);
    $("compile-button").addEventListener("click", compile);
    $("upload-button").addEventListener("click", upload);
    $("board-select").addEventListener("change", () => selectBoard($("board-select").value));
    $("menu-select-board").addEventListener("click", () => {closeMenus();$("board-select").focus();});
    $("menu-detect-board").addEventListener("click", () => {closeMenus();detectBoard();});
    $("refresh-ports").addEventListener("click", () => refreshPorts().catch(showError));
    $("port-select").addEventListener("change", () => { state.portExplicit = Boolean($("port-select").value); if (!state.portExplicit) $("upload-mode").value = "manual"; renderUploadMode(); });
    $("upload-mode").addEventListener("change", renderUploadMode);
    $("theme-select").addEventListener("change", (event) => setTheme(event.target.value));
    $("project-start-button").addEventListener("click", () => requestNewProject());
    $("archive-start-button").addEventListener("click", () => requestNewProject());
    $("confirm-project-start").addEventListener("click", startFrameworkProject);
    $("duplicate-project-button").addEventListener("click",()=>requestNewProject("duplicate"));
    $("recent-projects-button").addEventListener("click",showRecentProjects);
    $("close-recent-projects").addEventListener("click",()=>$("recent-projects-dialog").close());
    $("menu-restore-previous").addEventListener("click",()=>{ $("file-menu").open=false;if(!state.busy)runConversationCommand("이전 상태로 돌아가줘"); });
    $("menu-checkpoint").addEventListener("click",()=>{ $("file-menu").open=false;createCheckpoint(); });
    $("menu-history").addEventListener("click",()=>{ $("file-menu").open=false;showHistory(true);refreshRevisions().catch(showError); });
    $("cancel-project-start").addEventListener("click", () => $("project-start-dialog").close());
    $("project-start-dialog").addEventListener("cancel", (event) => { if (state.busy) event.preventDefault(); });
    $("settings-button").addEventListener("click", () => { closeMenus(); $("settings-dialog").showModal(); $("settings-dialog").scrollTop=0; });
    $("close-settings").addEventListener("click", () => $("settings-dialog").close());
    window.studioSelectBoard = selectBoard;
    window.createLibraryManager({ $, state, api, esc, setBusy, projectReadOnly, saveProject, refreshLibraries, toast,
      saveDraft: () => saveAll(false, false), activateOpenedProject });
    aiConnection = window.createAIConnection({ $, state, api, refreshStatus, saveProject, renderHardwareSupport, esc, toast });
    modelLibrary = window.createModelLibrary({ $, state, api, esc, projectReadOnly, saveProject, refreshStatus, refreshRevisions, renderHardwareSupport, toast });
    $("comment-language").addEventListener("change", () => {
      try { localStorage.setItem("hardware-studio-comment-language", commentLanguage()); } catch { /* Current session still applies. */ }
    });
    $("save-code").addEventListener("click", () => saveCurrentSketch());
    $("copy-code").addEventListener("click", async () => { try { await navigator.clipboard.writeText($("code-editor").value); toast("코드를 복사했습니다."); } catch { toast("자동 복사를 사용할 수 없습니다. 코드에서 Ctrl+A, Ctrl+C를 사용하세요."); } });
    $("code-editor").addEventListener("input", () => { updateEditorLines(); captureDraft(); });
    $("code-editor").addEventListener("scroll", syncEditorScroll);
    editorAssist = window.ArduinoEditor.attach({editor:$("code-editor"), getContext:() => ({
      path:state.activePath || state.entrypoint,
      sources:[...state.files.values()].filter(file => file.path !== state.activePath && /\.(ino|cpp|c|h|hpp)$/i.test(file.path)).map(file => file.draft ?? file.content ?? ""),
      symbols:(state.codeIndex?.files || []).filter(file => file.path !== state.activePath).flatMap(file => (file.symbols || []).map(symbol => ({...symbol,path:file.path}))),
      headers:[...(state.libraries || []).flatMap(library => (library.headers || []).map(header => header.replace(/^src\//,""))), ...[...state.files.keys()].filter(path => /\.h(pp)?$/i.test(path)).map(path => path.replace(/^main\//,""))]
    })});
    $("prompt").addEventListener("input", scheduleSave);
    $("prompt").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.altKey || event.isComposing || event.keyCode === 229 || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      event.stopPropagation(); // Keep the legacy Ctrl+Enter shortcut from submitting twice.
      if (!event.repeat) generate();
    });
    $("model-select").addEventListener("change", () => { scheduleSave(); renderHardwareSupport(); });
    $("gpu-recheck").addEventListener("click", refreshStatus);
    $("gpu-dialog-recheck").addEventListener("click", refreshStatus);
    $("close-gpu-dialog").addEventListener("click", () => $("gpu-support-dialog").close());
    document.addEventListener("click", (event) => { if (!event.target.closest("#example-prompt") || projectReadOnly()) return; const output = state.project?.assignments.find((a) => a.function === "digital_out"); $("prompt").value = window.studioI18n.translate(output ? `설정한 ${output.name || "LED"}(GPIO ${output.pin})를 1초 간격으로 켜고 꺼줘.` : "3번 핀에 연결한 LED를 1초마다 켜고 꺼줘."); $("prompt").focus(); scheduleSave(); });
    document.addEventListener("click", event => { const button = event.target.closest("[data-prompt]"); if (!button || projectReadOnly()) return; $("prompt").value = window.studioI18n.translate(button.dataset.prompt); $("prompt").focus(); scheduleSave(); });
    document.addEventListener("keydown", (event) => { if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229 && !document.querySelector("dialog[open]")) { event.preventDefault(); if (!event.repeat) generate(); } if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") { event.preventDefault(); if (!state.busy) saveCurrentSketch(event.shiftKey); } if ((event.ctrlKey || event.metaKey) && !document.querySelector("dialog[open]")) { if(event.key.toLowerCase()==="n"){event.preventDefault();requestNewProject();} if(event.key.toLowerCase()==="o"){event.preventDefault();openSketch();} } });
    window.addEventListener("beforeunload", (event) => { if ([...state.files.values()].some((file) => file.dirty)) { event.preventDefault(); event.returnValue = ""; } });
    $("benchmark-button").addEventListener("click", showBenchmarks);
    $("close-benchmarks").addEventListener("click", () => $("benchmark-dialog").close());
    $("benchmark-dialog").addEventListener("click", (event) => { if (event.target === $("benchmark-dialog")) { const rect = event.target.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) event.target.close(); } });
  }

  async function init() {
    preparePipelineMetrics();
    installEvents();
    try { $("comment-language").value = localStorage.getItem("hardware-studio-comment-language") === "en" ? "en" : "ko"; } catch { $("comment-language").value = "ko"; }
    $("theme-select").value = document.documentElement.dataset.theme || "light";
    $("upload-mode").value = "manual"; state.portExplicit = false; renderUploadMode();
    $("generate-button").disabled = true; $("compile-button").disabled = true;
    try {
      await api("/api/projects/arduino-workspace", {method:"POST",body:{}});
      const [board, project, connection] = await Promise.all([api("/api/board"), api("/api/project"), api("/api/ai-connection")]);
      state.aiConnection = connection;
      state.board = board;
      state.project = { ...project, assignments: project.assignments || [], library_ids: project.library_ids || [], model: project.model || "auto" };
      if (project.preferences?.comment_language) $("comment-language").value = project.preferences.comment_language;
      try { $("show-changes").checked = project.preferences?.show_changes ?? (localStorage.getItem("hardware-studio-show-changes") === "true"); } catch { $("show-changes").checked = Boolean(project.preferences?.show_changes); }
      renderFrameworkLabel();
      state.project.assignments.forEach((a, i) => { a.id ||= `assignment-${i}`; });
      state.metadataBaseline = metadataSnapshot();
      $("code-editor").value = project.code || "";
      $("prompt").value = project.prompt || "";
      $("model-select").value = state.project.model;
      updateEditorLines();
      await refreshWorkspace();
      await openFile(state.entrypoint);
      $("save-state").textContent = unnamedSketch() ? "저장 전 · 임시 보관" : (sketchNeedsSave() ? "스케치 저장 필요 · 작업 보관됨" : "스케치 저장됨");
      renderHardwareSupport(); applyProjectAccess();
      const results = await Promise.allSettled([refreshLibraries(), refreshStatus(), refreshPorts(), validate(), refreshCodeIndex(), refreshRevisions().then(refreshChat)]);
      const errors = results.filter((r) => r.status === "rejected");
      if (errors.length) showError(errors.map((r) => r.reason.message).join(" / "));
      applyProjectAccess();
      await refreshOrganization().catch(() => {});
      setInterval(() => { if (!document.hidden) refreshStatus().catch(() => {}); }, 15000);
    } catch (error) { $("save-state").textContent = "연결 실패"; showError(`작업실을 불러오지 못했습니다. ${error.message}`); }
  }
  init();
})();
