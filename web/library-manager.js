"use strict";
window.createLibraryManager = ({$, state, api, esc, setBusy, projectReadOnly, saveProject, refreshLibraries, toast, saveDraft, activateOpenedProject}) => {
  const button = document.createElement("button");
  button.type = "button"; button.id = "library-manager-button"; button.className = "button button-primary";
  button.textContent = "라이브러리 검색·설치";
  $("library-list").before(button);
  const dialog = document.createElement("dialog");
  dialog.id = "library-manager-dialog"; dialog.setAttribute("aria-labelledby", "library-manager-title");
  dialog.innerHTML = `<header><div><h2 id="library-manager-title">프로젝트에 기능을 더하세요</h2><p>Arduino 라이브러리를 검색하면 필요한 의존성도 함께 설치합니다.</p></div><button type="button" class="quiet-button" id="library-manager-close" aria-label="라이브러리 설치 닫기">✕</button></header>
    <form id="library-search-form" class="package-search"><label class="sr-only" for="library-search-query">라이브러리 이름</label><input id="library-search-query" type="search" placeholder="라이브러리 검색 · 예: Bounce2, SSD1306" minlength="2" maxlength="100" required><button class="button button-primary" type="submit">검색</button></form>
    <p id="library-manager-status" role="status">공용 보관함에 설치하고 현재 스케치에서도 사용할 수 있게 준비합니다.</p><div id="library-search-results"></div>
    <footer>보드에 따라 지원 기능이 다릅니다. 설치 후 선택한 보드에서 컴파일하세요. 로컬 ZIP·폴더 가져오기도 계속 사용할 수 있습니다.</footer>`;
  document.body.append(dialog);
  const examplesButton = document.createElement("button"); examplesButton.id = "library-examples-button";
  examplesButton.type = "button"; examplesButton.className = "button button-secondary"; examplesButton.textContent = "설치한 라이브러리 예제…";
  button.after(examplesButton);
  $("recent-projects-button").insertAdjacentHTML("afterend", '<button id="menu-library-examples" type="button">라이브러리 예제…</button>');
  const storage = document.createElement("details"); storage.className = "library-storage";
  storage.innerHTML = '<summary>라이브러리 설치 위치</summary><p>공용 보관함은 모든 스케치에서 사용합니다. 선택한 버전은 프로젝트에도 복사해 보관합니다.</p><label for="shared-library-path">공용 보관함</label><input id="shared-library-path" readonly><button id="open-shared-libraries" type="button" class="quiet-button">폴더 열기</button><label for="project-library-path">현재 프로젝트 사본</label><input id="project-library-path" readonly><p>직접 만든 라이브러리는 아래 ZIP·폴더 가져오기로 등록하세요. 원본 폴더는 수정하지 않습니다.</p>';
  examplesButton.after(storage);
  async function refreshStorage() {
    const paths = await api("/api/libraries/storage");
    $("shared-library-path").value = paths.shared; $("project-library-path").value = paths.project;
    $("open-shared-libraries").hidden = !window.pywebview?.api?.open_library_folder;
  }
  storage.addEventListener("toggle", () => { if (storage.open) refreshStorage().catch(e => toast(e.message)); });
  $("open-shared-libraries").addEventListener("click", async () => {
    const result = await window.pywebview.api.open_library_folder("shared"); if (result.error) toast(result.error);
  });
  const examplesDialog = document.createElement("dialog"); examplesDialog.id = "library-examples-dialog";
  examplesDialog.className = "settings-dialog library-examples-dialog";
  examplesDialog.setAttribute("aria-labelledby", "library-examples-title");
  examplesDialog.innerHTML = '<div class="dialog-heading"><div><h2 id="library-examples-title">라이브러리 예제</h2><p>예제를 새 스케치로 엽니다. 필요한 라이브러리도 함께 준비합니다.</p></div><button id="close-library-examples" type="button" class="quiet-button">닫기</button></div><div class="settings-content"><label class="field-label" for="example-library">설치된 라이브러리</label><select id="example-library"></select><p id="library-examples-status" role="status"></p><div id="library-examples-list"></div></div>';
  document.body.append(examplesDialog);
  let examples = [], exampleSequence = 0;
  async function loadExamples() {
    const sequence = ++exampleSequence, id = $("example-library").value;
    examples = []; $("library-examples-list").replaceChildren();
    if (!id) { $("library-examples-status").textContent = "라이브러리 관리에서 먼저 라이브러리를 설치하세요."; return; }
    $("library-examples-status").textContent = "예제를 확인하고 있습니다…";
    try {
      const data = await api("/api/libraries/examples?library_id=" + encodeURIComponent(id));
      if (sequence !== exampleSequence) return;
      examples = data.examples;
      $("library-examples-status").textContent = examples.length ? `${examples.length}개 예제 · 현재 스케치와 설치 원본은 보존됩니다.` : "이 라이브러리에는 .ino 예제가 없습니다.";
      $("library-examples-list").innerHTML = examples.map((row, i) => `<button type="button" class="library-example-row" data-open-example="${i}"><span>${esc(row.name)}</span><span>새 스케치로 열기</span></button>`).join("");
    } catch (error) { if (sequence === exampleSequence) $("library-examples-status").textContent = error.message; }
  }
  async function openExamples() {
    if (state.busy || projectReadOnly()) return;
    document.querySelectorAll(".app-menu[open]").forEach(menu => menu.open = false);
    try {
      await refreshLibraries();
      const libraries = state.libraries.filter(l => (l.framework || "arduino") === "arduino");
      $("example-library").innerHTML = libraries.map(l => `<option value="${esc(l.id)}">${esc(l.name)} · ${esc(l.version)}</option>`).join("");
      examplesDialog.showModal(); await loadExamples();
    } catch (error) { toast(error.message); }
  }
  examplesButton.addEventListener("click", openExamples);
  $("menu-library-examples").addEventListener("click", openExamples);
  $("close-library-examples").addEventListener("click", () => examplesDialog.close());
  $("example-library").addEventListener("change", loadExamples);
  $("library-examples-list").addEventListener("click", async event => {
    const selected = event.target.closest("[data-open-example]");
    if (!selected || state.busy) return;
    const example = examples[Number(selected.dataset.openExample)], libraryId = $("example-library").value;
    if (!example) return;
    try {
      await saveDraft(); setBusy(true, "example-open");
      const result = await api("/api/libraries/examples/open", {method:"POST", body:{library_id:libraryId, path:example.path, expected_workspace_revision:state.revisions.workspace_revision}});
      examplesDialog.close(); $("sketch-tools-dialog").close();
      await activateOpenedProject(result); toast(`${example.name} 예제를 새 스케치로 열었습니다.`);
    } catch (error) { $("library-examples-status").textContent = error.message; }
    finally { setBusy(false); }
  });
  let results = [], installing = false, timer, queryNumber = 0;
  const message = text => { $("library-manager-status").textContent = text; };
  function render() {
    $("library-search-results").innerHTML = results.map((row, i) => `<article class="registry-library"><div><h3>${esc(row.name)}</h3><p>${esc(row.sentence)}</p><small>${esc((row.architectures || []).join(", "))} · ${esc(row.author)}</small></div><div class="registry-actions"><label class="sr-only" for="library-version-${i}">${esc(row.name)} 버전</label><select id="library-version-${i}" ${installing ? "disabled" : ""}>${row.versions.map(v => `<option>${esc(v)}</option>`).join("")}</select><button class="button button-primary" type="button" data-library-install="${i}" ${installing ? "disabled" : ""}>설치</button></div></article>`).join("");
  }
  async function finish(progress, apply) {
    clearTimeout(timer);
    if (progress.success && apply) {
      const identity = await api("/api/project/document");
      if (identity.profile === progress.project_id) {
        const added = progress.libraries || [], names = new Set(added.map(l => l.name));
        const old = new Set(state.libraries.filter(l => names.has(l.name)).map(l => l.id));
        state.project.library_ids = [...new Set([...state.project.library_ids.filter(id => !old.has(id)), ...added.map(l => l.id)])];
        await saveProject();
      }
    }
    await refreshLibraries();
    message(progress.success ? `설치 완료 · ${(progress.libraries || []).map(l => l.name).join(", ")}` : progress.log);
    installing = false; setBusy(false); render();
  }
  function poll(apply) {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try {
        const progress = await api("/api/libraries/install-progress"); message(progress.log);
        if (progress.active) poll(apply); else await finish(progress, apply);
      } catch (error) { message(error.message + " · 다시 확인하는 중"); poll(apply); }
    }, 1200);
  }
  button.addEventListener("click", async () => {
    if (projectReadOnly() || state.project?.framework !== "arduino") return toast("Arduino 프로젝트에서 사용할 수 있습니다.");
    dialog.showModal(); $("library-search-query").focus();
    try { const p = await api("/api/libraries/install-progress"); if (p.active) {installing = true; setBusy(true); render(); poll(false);} }
    catch (error) {message(error.message);}
  });
  $("library-manager-close").addEventListener("click", () => dialog.close());
  $("library-search-form").addEventListener("submit", async event => {
    event.preventDefault(); if (installing) return;
    const request = ++queryNumber; message("공식 라이브러리 목록을 검색하고 있습니다…");
    try {
      const data = await api("/api/libraries/search?q=" + encodeURIComponent($("library-search-query").value.trim()));
      if (request !== queryNumber) return;
      results = data.libraries; render(); message(results.length ? `${results.length}개 결과 · 원하는 버전을 선택해 설치하세요.` : "검색 결과가 없습니다. 라이브러리 이름으로 다시 검색하세요.");
    } catch(error) {message(error.message);}
  });
  dialog.addEventListener("click", async event => {
    const install = event.target.closest("[data-library-install]"); if (!install || installing || state.busy) return;
    const i = Number(install.dataset.libraryInstall), row = results[i], version = $("library-version-" + i).value;
    installing = true; setBusy(true); render();
    try {
      await saveProject();
      const progress = await api("/api/libraries/install", {method:"POST", body:{name:row.name, version}});
      message(progress.log); poll(true);
    } catch(error) {installing = false; setBusy(false); render(); message(error.message);}
  });
};
