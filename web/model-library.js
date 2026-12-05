"use strict";

window.createModelLibrary = ({ $, state, api, esc, projectReadOnly, saveProject, refreshStatus, refreshRevisions, renderHardwareSupport, toast }) => {
  let library = null, timer, requesting = false, actionPending = false;
  const activeStates = new Set(["starting", "downloading", "verifying", "cancelling"]);
  const size = (n) => `${(Number(n || 0) / 1024 ** 3).toFixed(2)} GiB`;
  const memory = (n) => n == null ? "확인 불가" : `${(n / 1024).toFixed(1)} GB`;
  const selected = () => $("model-select").value || "auto";

  function render() {
    if (!library) return;
    const hardware = library.hardware, gpu = hardware.selected_gpu;
    $("model-library-gpu").textContent = hardware.cpu_default ? "CPU · 로컬 AI" : gpu ? gpu.name : "지원 GPU 확인 필요";
    $("model-library-memory").textContent = gpu && !hardware.cpu_default ? `전용 메모리 ${memory(gpu.total_mib)} · 현재 여유 ${memory(gpu.free_mib)}` : hardware.message;
    $("model-library-directory").textContent = library.directory;
    const current = library.models.find((m) => m.id === (selected() === "auto" ? hardware.auto_model : selected()));
    $("model-library-current").textContent = selected() === "auto" ? `자동 선택${current ? ` · ${current.name}` : " · 사용 가능한 모델을 다운로드하세요"}` : current?.name || selected();
    $("model-library-auto").disabled = selected() === "auto" || state.busy || actionPending || projectReadOnly() || !state.project;
    $("model-library-auto").textContent = selected() === "auto" ? "자동 선택 사용 중" : "메모리에 맞춰 자동 선택";
    const query = $("model-library-filter").value.trim().toLowerCase();
    const models = library.models.filter((m) => `${m.name} ${m.repo}`.toLowerCase().includes(query))
      .sort((a, b) => Number(b.recommended) - Number(a.recommended) || Number(b.supported) - Number(a.supported));
    $("model-library-count").textContent = `모델 ${models.length}개 · 설치됨 ${library.models.filter((m) => m.download.installed).length}개`;
    const downloading = library.models.some((m) => activeStates.has(m.download.state));
    const focused = document.activeElement?.closest("[data-model-action]");
    const focusKey = focused && [focused.dataset.modelId, focused.dataset.modelAction];
    $("model-library-list").innerHTML = models.length ? models.map((model) => {
      const d = model.download, active = activeStates.has(d.state), applied = selected() === model.id;
      const percent = Math.min(100, 100 * (d.state === "verifying" ? d.verified_bytes || 0 : d.downloaded_bytes) / d.total_bytes);
      const labels = { starting: "연결 중", downloading: "다운로드 중", verifying: "파일 검증 중", cancelling: "일시정지 중", paused: "일시정지됨", error: "다운로드 실패", installed: "설치됨", missing: "다운로드 필요" };
      const retry = d.resumable ? "이어받기" : d.state === "error" ? "다시 다운로드" : "다운로드";
      const statusText = `${labels[d.state] || "확인 중"}${active || d.resumable ? ` · ${percent.toFixed(0)}%` : ""}`;
      let action;
      if (active) action = `<button class="button button-secondary" data-model-action="cancel" data-model-id="${model.id}" ${d.state === "cancelling" || actionPending ? "disabled" : ""}>${d.state === "cancelling" ? "일시정지 중…" : "일시정지"}</button>`;
      else if (d.installed) action = `<button class="button ${applied ? "button-secondary" : "button-primary"}" data-model-action="apply" data-model-id="${model.id}" ${applied || !model.available || state.busy || actionPending || projectReadOnly() || !state.project ? "disabled" : ""}>${applied ? "적용됨" : "적용"}</button>`;
      else action = `<button class="button button-primary" data-model-action="download" data-model-id="${model.id}" ${downloading || actionPending ? "disabled" : ""}>${retry}</button>`;
      return `<article class="model-library-row" data-model-row="${model.id}">
        <div class="model-library-row-top"><div class="model-library-identity"><h3>${esc(model.name.replace(" · 실험용", ""))}</h3><div class="model-library-badges">${model.recommended ? '<span class="model-badge recommended">이 PC에 권장</span>' : ""}${model.experimental ? '<span class="model-badge">실험용</span>' : ""}${selected() === "auto" && hardware.auto_model === model.id ? '<span class="model-badge">자동 선택 대상</span>' : ""}</div></div><div class="model-library-action">${action}</div></div>
        <p class="model-library-spec">${size(model.bytes)} 다운로드 <span>·</span> ${esc(model.memory_label)} <span>·</span> GGUF</p>
        <p class="model-library-description">${esc(model.description)}</p>
        <div class="model-library-validation">${esc(model.validation)}</div>
        ${!model.supported ? `<p class="model-library-warning"><span>${esc(model.reason)}</span> <span>다운로드 후 이 PC에서 적용할 수는 없습니다.</span></p>` : !library.hardware.runtime_available ? '<p class="model-library-warning">CUDA 실행 환경을 준비한 뒤 적용할 수 있습니다.</p>' : ""}
        <div class="model-library-download"><span class="model-download-state" role="status">${statusText}</span><a href="${esc(model.source_url)}" data-model-source="${model.id}" target="_blank" rel="noopener noreferrer">Hugging Face 원본</a></div>
        ${active || d.resumable ? `<progress max="100" value="${percent}" aria-label="${esc(model.name)} ${d.state === "verifying" ? "파일 검증" : "다운로드"} 진행률"></progress><p class="model-library-transfer">${size(d.downloaded_bytes)} / ${size(d.total_bytes)}${d.speed_bps > 0 && d.state === "downloading" ? ` · ${(d.speed_bps / 1024 ** 2).toFixed(1)} MiB/s` : ""}</p>` : ""}
        ${d.error ? `<p class="model-library-error" role="alert">${esc(d.error)}</p>` : ""}
      </article>`;
    }).join("") : '<p class="model-library-empty">일치하는 모델이 없습니다. 등록된 Qwen 모델 이름으로 검색하세요.</p>';
    if (focusKey) $("model-library-list").querySelector(`[data-model-id="${focusKey[0]}"][data-model-action="${focusKey[1]}"]:not(:disabled)`)?.focus({ preventScroll: true });
  }

  async function load() {
    library = await api("/api/models");
    render();
  }

  function pollLater() {
    clearTimeout(timer);
    if ($("model-library-dialog").open) timer = setTimeout(poll, 900);
  }

  async function poll() {
    if (requesting || !$("model-library-dialog").open) return pollLater();
    requesting = true;
    try {
      if (!library) await load();
      else {
        const result = await api("/api/models/downloads");
        let completed = false;
        for (const model of library.models) {
          const latest = result.downloads[model.id];
          if (!latest) continue;
          if (latest.installed !== model.download.installed) completed = true;
          model.download = latest;
        }
        if (completed) { await refreshStatus(); await load(); }
        else render();
      }
      $("model-library-connection").textContent = "";
    } catch (error) {
      $("model-library-connection").textContent = `상태를 갱신하지 못했습니다. ${error.message}`;
    } finally { requesting = false; pollLater(); }
  }

  async function apply(modelId) {
    if (state.busy || projectReadOnly() || !state.project) return;
    await refreshStatus();
    if (modelId !== "auto" && !state.status?.models?.find((m) => m.id === modelId)?.available) throw new Error("이 모델을 적용할 수 없습니다. 설치와 GPU 상태를 다시 확인하세요.");
    const previous = selected();
    $("model-select").value = modelId;
    try { await saveProject(); }
    catch (error) { $("model-select").value = previous; state.project.model = previous; throw error; }
    renderHardwareSupport();
    refreshRevisions().catch(() => {});
    $("model-library-message").textContent = "적용했습니다. 다음 생성 요청부터 선택한 모델을 사용합니다.";
    toast("모델 설정을 적용했습니다.");
    await load();
  }

  async function action(modelId, name) {
    if (actionPending) return;
    actionPending = true; render();
    $("model-library-message").textContent = "";
    try {
      if (name === "apply") await apply(modelId);
      else {
        const result = await api(`/api/models/${encodeURIComponent(modelId)}/${name}`, { method: "POST" });
        const model = library?.models.find((m) => m.id === modelId);
        if (model) model.download = result;
      }
    } catch (error) { $("model-library-message").textContent = error.message; }
    finally { actionPending = false; render(); pollLater(); }
  }

  async function open() {
    clearTimeout(timer);
    library = null;
    $("model-library-list").innerHTML = '<p class="model-library-empty">모델 목록을 확인하고 있습니다…</p>';
    $("model-library-auto").disabled = true;
    $("model-library-current").textContent = "확인 중…";
    $("model-library-dialog").showModal();
    $("model-library-message").textContent = "";
    try { await refreshStatus(); await load(); }
    catch (error) { $("model-library-connection").textContent = error.message; }
    pollLater();
  }
  $("open-model-library").addEventListener("click", open);
  $("close-model-library").addEventListener("click", () => $("model-library-dialog").close());
  $("model-library-dialog").addEventListener("close", () => clearTimeout(timer));
  $("model-library-filter").addEventListener("input", render);
  $("model-library-auto").addEventListener("click", () => action("auto", "apply"));
  $("model-library-list").addEventListener("click", (event) => {
    const source = event.target.closest("[data-model-source]");
    if (source && window.pywebview?.api?.open_model_source) {
      event.preventDefault();
      window.pywebview.api.open_model_source(source.dataset.modelSource).then((result) => {
        if (result.error) $("model-library-message").textContent = result.error;
      }).catch(() => { $("model-library-message").textContent = "기본 브라우저를 열지 못했습니다."; });
      return;
    }
    const button = event.target.closest("[data-model-action]");
    if (button && !button.disabled) action(button.dataset.modelId, button.dataset.modelAction);
  });
  return { render, open };
};
