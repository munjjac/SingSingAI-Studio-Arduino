"use strict";
(() => {
  const select = document.getElementById("board-select");
  const button = document.createElement("button");
  button.id = "board-manager-button"; button.type = "button"; button.className = "quiet-button";
  button.textContent = "보드 관리"; button.title = "기본 보드와 확장 보드 패키지 설치";
  select.insertAdjacentElement("afterend", button);
  const dialog = document.createElement("dialog");
  dialog.id = "board-manager-dialog"; dialog.setAttribute("aria-labelledby", "board-manager-title");
  dialog.innerHTML = `<header><div><span class="board-eyebrow">HARDWARE / BOARDS</span><h2 id="board-manager-title">사용할 보드를 준비하세요</h2></div><button type="button" class="quiet-button" id="close-board-manager" aria-label="보드 관리 닫기">✕</button></header>
    <p class="board-manager-intro">기본 Arduino 보드부터 시작하고, 필요할 때 확장 보드 패키지를 설치하세요. 설치에는 인터넷이 필요하며, 완료 후 로컬에서 컴파일할 수 있습니다.</p>
    <details id="board-source-settings"><summary>추가 보드와 보드 옵션</summary><p>제작사의 보드 패키지 주소를 등록할 수 있습니다. 보드 패키지에는 컴파일·업로드 도구가 포함됩니다.</p><form id="board-index-form" class="package-search"><label class="sr-only" for="board-index-url">보드 패키지 HTTPS 주소</label><input id="board-index-url" type="url" placeholder="https://…/package_…_index.json" required><button class="button button-secondary" type="submit">주소 추가</button></form><button id="refresh-board-indexes" class="button button-secondary" type="button">전체 보드 패키지 목록 갱신</button><button id="configure-selected-board" class="button button-secondary" type="button">선택 보드 옵션</button><p id="board-index-status" role="status"></p><div id="board-options-area"></div></details><label class="sr-only" for="board-package-filter">보드 패키지 검색</label><input id="board-package-filter" type="search" placeholder="패키지 검색 · Arduino, SparkFun, ESP32…"><div id="board-packages-list" aria-live="polite"></div>
    <div id="board-install-status" role="status"></div><details id="board-install-details"><summary>설치 로그</summary><pre id="board-install-log"></pre></details>
    <footer>Pro Micro는 보드에 표시된 전압·클록을 선택하세요. Nano 호환 보드는 Old Bootloader 항목도 지원합니다.</footer>`;
  document.body.append(dialog);
  let boards = [], packages = [], current, framework, timer, loading;
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  async function api(url, body) {
    const response = await fetch(url, body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "보드 패키지를 확인하지 못했습니다.");
    return result;
  }
  function options() {
    if (!boards.length) {
      if (current && ![...select.options].some(o => o.value === current)) select.add(new Option(current, current));
      select.value = current; return;
    }
    const available = framework === "espidf" ? boards.filter(b => b.target !== "avr") : boards;
    select.replaceChildren();
    for (const [label, predicate] of [["Arduino", b => ["arduino:avr", "SparkFun:avr"].includes(b.package)], ["확장 · ESP32", b => b.package === "esp32:esp32"], ["추가 보드", b => !["arduino:avr", "SparkFun:avr", "esp32:esp32"].includes(b.package)]]) {
      const group = document.createElement("optgroup"); group.label = label;
      for (const board of available.filter(predicate)) {
        const installed = packages.find(p => p.id === board.package);
        group.append(new Option(board.label + (installed && !installed.ready ? " · 패키지 설치 필요" : ""), board.id));
      }
      if (group.children.length) select.append(group);
    }
    if (current && ![...select.options].some(o => o.value === current)) select.add(new Option("보드 옵션 적용 · " + current.replace("fqbn:", ""), current));
    select.value = current;
  }
  async function catalog() {
    const result = await api("/api/boards"); boards = result.boards; options();
  }
  window.renderBoardChoices = (board, fw) => {
    const changed = framework !== fw; current = board; framework = fw; options();
    if ((!boards.length || changed) && !loading) loading = catalog().catch(() => {}).finally(() => {loading = null;});
  };
  function renderPackages(active) {
    document.getElementById("board-packages-list").innerHTML = packages.filter(p => (p.name + " " + p.description).toLowerCase().includes(document.getElementById("board-package-filter").value.toLowerCase())).map(p => `<article class="board-package"><div class="board-package-mark ${p.kind === "확장" ? "extension" : ""}">${p.kind === "확장" ? "+" : "✓"}</div><div class="board-package-copy"><div class="board-package-heading"><h3>${esc(p.name)}</h3><span class="board-kind">${esc(p.kind)}</span></div><p>${esc(p.description)}</p><small>${esc(p.vendor)} · 기본 버전 ${esc(p.version)}${p.installed_version ? ` · 설치됨 ${esc(p.installed_version)}` : " · 미설치"}</small>${p.versions?.length > 1 ? `<select aria-label="${esc(p.name)} 버전" data-package-version="${esc(p.id)}">${p.versions.map(v => `<option ${p.installed_version === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>` : ""}</div><button class="button ${p.ready ? "button-secondary" : "button-primary"}" type="button" data-package="${esc(p.id)}" ${active ? "disabled" : ""}>${p.ready ? "설치 확인" : "설치"}</button></article>`).join("");
  }
  function progress(state) {
    const labels = {index:"공식 보드 목록 확인 중",installing:"패키지 다운로드·설치 중",verifying:"설치 확인 중",complete:"설치 완료 · 상단에서 보드를 선택하세요",failed:"설치하지 못했습니다. 로그를 확인하고 다시 시도하세요."};
    document.getElementById("board-install-status").textContent = labels[state.stage] || "컴파일에 필요한 코어와 도구를 함께 설치합니다.";
    document.getElementById("board-install-status").classList.toggle("install-active", !!state.active);
    document.getElementById("board-install-log").textContent = state.log || "아직 설치 작업이 없습니다.";
    renderPackages(state.active);
  }
  async function refresh() {
    try { const data = await api("/api/board-packages"); packages = data.packages; options(); progress(data.progress); if (data.progress.active) poll(); }
    catch(error) { document.getElementById("board-install-status").textContent = error.message; }
  }
  function poll() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try { const state = await api("/api/board-packages/progress"); progress(state); if (state.active) poll(); else { await refresh(); await catalog(); } }
      catch(error) { document.getElementById("board-install-status").textContent = error.message; }
    }, 1500);
  }
  document.getElementById("board-package-filter").addEventListener("input", () => renderPackages(false));
  async function updateIndexes(url) {
    const status = document.getElementById("board-index-status"); status.textContent = "보드 목록을 내려받는 중…";
    try { const result = await api("/api/board-packages/indexes", url ? {url} : {}); packages = result.packages; renderPackages(false); status.textContent = `${result.indexes.length}개 목록 등록 · ${packages.length}개 패키지`; }
    catch(error) {status.textContent = error.message;}
  }
  document.getElementById("board-index-form").addEventListener("submit", event => {event.preventDefault(); updateIndexes(document.getElementById("board-index-url").value.trim());});
  document.getElementById("refresh-board-indexes").addEventListener("click", () => updateIndexes());
  document.getElementById("configure-selected-board").addEventListener("click", async () => {
    const area = document.getElementById("board-options-area");
    if (framework !== "arduino") {area.textContent = "Arduino 프로젝트에서 보드 옵션을 변경하세요."; return;}
    const fqbn = current?.startsWith("fqbn:") ? current.slice(5) : boards.find(b => b.id === current)?.fqbn;
    try {
      const result = await api("/api/boards/options?fqbn=" + encodeURIComponent(fqbn));
      area.innerHTML = `<h3>${esc(result.name)}</h3><div class="board-options-grid">${result.menus.map(menu => `<label>${esc(menu.label)}<select class="board-option-select" data-board-option="${esc(menu.id)}">${menu.options.map(o => `<option value="${esc(o.id)}" ${menu.value === o.id ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select></label>`).join("")}</div>${result.menus.length ? '<button id="apply-board-options" class="button button-primary" type="button">보드 옵션 적용</button><p>추가 옵션을 적용한 보드는 자동 핀 검사 대상에서 제외됩니다.</p>' : '<p>이 보드는 추가 옵션이 없습니다.</p>'}`;
      document.getElementById("apply-board-options")?.addEventListener("click", async () => {
        const values = [...area.querySelectorAll("[data-board-option]")].map(e => e.dataset.boardOption + "=" + e.value).join(",");
        const value = "fqbn:" + fqbn.split(":").slice(0,3).join(":") + (values ? ":" + values : "");
        await window.studioSelectBoard(value); dialog.close();
      });
    } catch(error) {area.textContent = error.message;}
  });
  button.addEventListener("click", () => {dialog.showModal(); refresh();});
  document.getElementById("close-board-manager").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", async event => {
    const install = event.target.closest("[data-package]"); if (!install) return;
    renderPackages(true);
    try { progress(await api("/api/board-packages/install", {package:install.dataset.package, version:[...dialog.querySelectorAll("[data-package-version]")].find(e => e.dataset.packageVersion === install.dataset.package)?.value})); poll(); }
    catch(error) {renderPackages(false); document.getElementById("board-install-status").textContent = error.message;}
  });
})();
