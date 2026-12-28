/* Playwright BDD Studio — Client Logic */

const SPEED_PRESETS = {
  fast: { slow_mo_ms: 0, step_pause_ms: 0, video_speed_factor: 1.2 },
  qa_normal: { slow_mo_ms: 150, step_pause_ms: 400, video_speed_factor: 1.0 },
  qa_training: { slow_mo_ms: 350, step_pause_ms: 1200, video_speed_factor: 1.0 },
  end_user_manual: { slow_mo_ms: 500, step_pause_ms: 1800, video_speed_factor: 1.0 },
};

const state = {
  info: null,
  catalog: null,
  purposes: [],
  roleFilter: "all",
  tagFilter: "",
  search: "",
  showIgnored: false,
  selectedKeys: new Set(),
  focusedKey: "",
  editorPurposeId: "end_user",
  editorData: null,
  activeRunId: null,
  eventSource: null,
  frameTimer: null,
  runs: [],
  selectedRun: null,
  selectedScenario: null,
  playerVttCues: [],
};

const $ = (id) => document.getElementById(id);

function syncRangeVisual(input) {
  if (!input) return;
  input.style.setProperty("--attr-min", input.min || "0");
  input.style.setProperty("--attr-max", input.max || "100");
  input.style.setProperty("--control-value", input.value);
}

function updateSpeedOutputs() {
  const slow = $("slider-slowmo");
  const pause = $("slider-pause");
  const speed = $("slider-video-speed");
  $("out-slowmo").textContent = `${slow.value} ms`;
  $("out-pause").textContent = `${pause.value} ms`;
  $("out-video-speed").textContent = `${Number(speed.value).toFixed(1)}x`;
  slow.setAttribute("aria-valuetext", `${slow.value} milisegundos`);
  pause.setAttribute("aria-valuetext", `${pause.value} milisegundos`);
  speed.setAttribute("aria-valuetext", `${Number(speed.value).toFixed(1)} por`);
  syncRangeVisual(slow);
  syncRangeVisual(pause);
  syncRangeVisual(speed);
}

function applySpeedPreset(presetName) {
  const p = SPEED_PRESETS[presetName];
  if (!p) return;
  $("slider-slowmo").value = String(p.slow_mo_ms);
  $("slider-pause").value = String(p.step_pause_ms);
  $("slider-video-speed").value = String(p.video_speed_factor);
  updateSpeedOutputs();
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.preset === presetName);
  });
}

function getActivePreset() {
  const active = document.querySelector(".preset-btn.is-active");
  return active ? active.dataset.preset : "custom";
}

function getPurpose(purposeId) {
  return (
    state.purposes.find((p) => p.id === purposeId) ||
    state.purposes[0] || {
      id: "end_user",
      label: "Manual de Usuario",
      badge_text: "MANUAL DE USUARIO",
      accent_color: "#10b981",
      description: "",
    }
  );
}

function switchTab(tabName) {
  document.querySelectorAll('[role="tab"]').forEach((tab) => {
    const selected = tab.dataset.tab === tabName;
    tab.setAttribute("aria-selected", selected ? "true" : "false");
    const panel = $(`panel-${tab.dataset.tab}`);
    if (panel) {
      if (selected) {
        panel.removeAttribute("hidden");
        panel.setAttribute("tabindex", "0");
      } else {
        panel.hidden = "until-found";
        panel.removeAttribute("tabindex");
      }
    }
  });
  if (tabName === "recordings") {
    loadRuns();
  }
}

async function apiJson(url, options = {}) {
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      msg = data.detail || msg;
    } catch {
      // keep status message
    }
    throw new Error(msg);
  }
  return resp.json();
}

function renderPurposeSelects() {
  const selects = ["run-purpose-select", "editor-purpose-select", "player-purpose-select"];
  for (const id of selects) {
    const sel = $(id);
    if (!sel) continue;
    const prev = sel.value || "end_user";
    sel.innerHTML = "";
    for (const p of state.purposes) {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.label;
      sel.appendChild(opt);
    }
    if (state.purposes.some((p) => p.id === prev)) {
      sel.value = prev;
    }
  }
  const runPurpose = getPurpose($("run-purpose-select").value);
  $("run-purpose-desc").textContent = runPurpose.description || "";
  $("live-caption-badge").textContent = runPurpose.badge_text;
  $("live-caption-badge").style.background = runPurpose.accent_color;
  $("live-caption-bar").style.borderTopColor = runPurpose.accent_color;
}

function renderPurposesModalList() {
  const container = $("purposes-list");
  container.innerHTML = "";
  for (const p of state.purposes) {
    const row = document.createElement("div");
    row.className = "purpose-item";
    const info = document.createElement("div");
    const badge = document.createElement("span");
    badge.className = "caption-badge";
    badge.textContent = p.badge_text;
    badge.style.background = p.accent_color;
    const title = document.createElement("strong");
    title.textContent = ` ${p.label}`;
    const desc = document.createElement("div");
    desc.className = "muted";
    desc.textContent = p.description || p.id;
    info.append(badge, title, desc);
    row.appendChild(info);

    if (!p.builtin) {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Eliminar";
      del.addEventListener("click", async () => {
        await apiJson(`/api/purposes/${encodeURIComponent(p.id)}`, { method: "DELETE" });
        state.purposes = await apiJson("/api/purposes");
        renderPurposeSelects();
        renderPurposesModalList();
      });
      row.appendChild(del);
    }
    container.appendChild(row);
  }
}

function getFilteredFeatures() {
  if (!state.catalog) return [];
  const q = state.search.trim().toLowerCase();
  const activeTag = state.tagFilter;
  const out = [];
  for (const feat of state.catalog.features) {
    if (state.roleFilter !== "all" && feat.role_group !== state.roleFilter) {
      continue;
    }
    const matching = feat.scenarios.filter((sc) => {
      if (!state.showIgnored && sc.is_ignored) return false;
      if (activeTag && !sc.tags.includes(activeTag)) return false;
      if (!q) return true;
      const hay = [
        sc.tc_id,
        sc.scenario_name,
        feat.feature_name,
        feat.feature_rel_path,
        ...sc.tags,
        ...sc.steps.map((s) => `${s.keyword} ${s.name}`),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
    if (matching.length > 0) {
      out.push({ ...feat, scenarios: matching });
    }
  }
  return out;
}

function updateSelectionLabel() {
  $("selected-count-label").textContent = `${state.selectedKeys.size} seleccionados`;
}

function renderCatalog() {
  const tree = $("catalog-tree");
  tree.innerHTML = "";
  const features = getFilteredFeatures();
  const activePurpose = $("run-purpose-select").value || "end_user";

  if (features.length === 0) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.style.padding = "1rem";
    empty.textContent = "No hay escenarios que coincidan con el filtro.";
    tree.appendChild(empty);
    return;
  }

  for (const feat of features) {
    const group = document.createElement("section");
    group.className = "feature-group";

    const head = document.createElement("div");
    head.className = "feature-header";
    const featChk = document.createElement("input");
    featChk.type = "checkbox";
    featChk.ariaLabel = `Seleccionar feature ${feat.feature_name}`;
    const allSelected = feat.scenarios.every((s) => state.selectedKeys.has(s.scenario_key));
    featChk.checked = allSelected;
    featChk.addEventListener("change", () => {
      for (const s of feat.scenarios) {
        if (featChk.checked) state.selectedKeys.add(s.scenario_key);
        else state.selectedKeys.delete(s.scenario_key);
      }
      updateSelectionLabel();
      renderCatalog();
    });

    const roleTag = document.createElement("span");
    roleTag.className = "feature-role-tag";
    roleTag.textContent = feat.role_group;

    const fname = document.createElement("span");
    fname.textContent = feat.feature_name;
    head.append(featChk, roleTag, fname);
    group.appendChild(head);

    for (const sc of feat.scenarios) {
      const row = document.createElement("div");
      row.className = "scenario-row";
      if (sc.scenario_key === state.focusedKey) row.classList.add("is-focused");
      if (sc.is_ignored) row.classList.add("is-ignored");

      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = state.selectedKeys.has(sc.scenario_key);
      chk.ariaLabel = sc.scenario_name;
      chk.addEventListener("change", () => {
        if (chk.checked) state.selectedKeys.add(sc.scenario_key);
        else state.selectedKeys.delete(sc.scenario_key);
        updateSelectionLabel();
      });

      const main = document.createElement("div");
      main.className = "scenario-main";
      main.addEventListener("click", () => openScenarioEditor(sc.scenario_key));

      const title = document.createElement("div");
      title.className = "scenario-title";
      title.textContent = sc.scenario_name;

      const meta = document.createElement("div");
      meta.className = "scenario-meta";
      if (sc.tc_id) {
        const tc = document.createElement("span");
        tc.className = "tc-chip";
        tc.textContent = sc.tc_id;
        meta.appendChild(tc);
      }
      const stepsBadge = document.createElement("span");
      stepsBadge.textContent = `${sc.steps.length} pasos`;
      meta.appendChild(stepsBadge);
      if (sc.annotated_purposes.includes(activePurpose)) {
        const ann = document.createElement("span");
        ann.textContent = "✍️";
        ann.title = "Tiene textos explicativos personalizados";
        meta.appendChild(ann);
      }
      if (sc.is_ignored) {
        const ig = document.createElement("span");
        ig.className = "ignored-chip";
        ig.textContent = "@ignore";
        meta.appendChild(ig);
      }

      main.append(title, meta);

      const actions = document.createElement("div");
      actions.className = "scenario-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "icon-btn";
      editBtn.title = "Editar textos explicativos";
      editBtn.textContent = "✍️";
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openScenarioEditor(sc.scenario_key);
      });

      const runBtn = document.createElement("button");
      runBtn.type = "button";
      runBtn.className = "icon-btn";
      runBtn.title = "Ejecutar y grabar este escenario";
      runBtn.textContent = "▶";
      runBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        state.selectedKeys.clear();
        state.selectedKeys.add(sc.scenario_key);
        updateSelectionLabel();
        renderCatalog();
        switchTab("run");
        await startRun([sc.scenario_key]);
      });

      actions.append(editBtn, runBtn);
      row.append(chk, main, actions);
      group.appendChild(row);
    }

    tree.appendChild(group);
  }
}

function renderRoleFilters() {
  const pills = $("role-filter-pills");
  pills.innerHTML = "";
  const roles = ["all", ...(state.catalog?.roles || [])];
  for (const r of roles) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `role-pill${state.roleFilter === r ? " is-active" : ""}`;
    btn.textContent = r === "all" ? "Todos" : r;
    btn.addEventListener("click", () => {
      state.roleFilter = r;
      renderRoleFilters();
      renderCatalog();
    });
    pills.appendChild(btn);
  }

  const tagSel = $("tag-filter-select");
  const prev = tagSel.value;
  tagSel.innerHTML = '<option value="">Todas las etiquetas</option>';
  for (const t of state.catalog?.all_tags || []) {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = `@${t}`;
    tagSel.appendChild(opt);
  }
  tagSel.value = prev;
}

/* ---------------- Annotations Editor ---------------- */

async function openScenarioEditor(scenarioKey) {
  state.focusedKey = scenarioKey;
  state.editorPurposeId = $("editor-purpose-select").value || "end_user";
  renderCatalog();
  switchTab("annotations");
  $("editor-feedback").hidden = true;
  const data = await apiJson(`/api/annotations/${encodeURIComponent(scenarioKey)}`);
  state.editorData = data;
  renderEditor();
}

function renderEditor() {
  const data = state.editorData;
  if (!data) return;
  const purposeId = $("editor-purpose-select").value || "end_user";
  state.editorPurposeId = purposeId;
  const bundle = data.annotations_by_purpose[purposeId] || {
    intro_title: "",
    intro_body: "",
    steps: [],
  };

  $("editor-scenario-tc").textContent = data.tc_id || "SIN ID";
  $("editor-scenario-title").textContent = data.scenario_name;
  $("editor-scenario-path").textContent = `${data.feature_name} • ${data.scenario_key}`;
  $("editor-intro-title").value = bundle.intro_title || "";
  $("editor-intro-body").value = bundle.intro_body || "";

  const list = $("editor-steps-list");
  list.innerHTML = "";

  for (const st of bundle.steps) {
    const card = document.createElement("article");
    card.className = "step-editor-card";
    card.dataset.stepIndex = String(st.step_index);
    card.dataset.stepSignature = st.step_signature || `${st.keyword} ${st.gherkin_text}`;

    const head = document.createElement("div");
    head.className = "step-editor-head";

    const ref = document.createElement("span");
    ref.className = "gherkin-ref";
    ref.textContent = `#${st.step_index + 1}  ${st.keyword} ${st.gherkin_text}`;

    const visLabel = document.createElement("label");
    visLabel.className = "inline-check";
    const visChk = document.createElement("input");
    visChk.type = "checkbox";
    visChk.className = "step-enabled-chk";
    visChk.checked = st.enabled !== false;
    const visSpan = document.createElement("span");
    visSpan.textContent = "Mostrar en video";
    visLabel.append(visChk, visSpan);
    head.append(ref, visLabel);

    const grid = document.createElement("div");
    grid.className = "cards-grid-2";

    const fTitle = document.createElement("div");
    fTitle.className = "field-group";
    const lTitle = document.createElement("label");
    lTitle.textContent = "Título explicativo";
    const iTitle = document.createElement("input");
    iTitle.type = "text";
    iTitle.className = "step-title-input";
    iTitle.value = st.title || "";
    fTitle.append(lTitle, iTitle);

    const fNote = document.createElement("div");
    fNote.className = "field-group";
    const lNote = document.createElement("label");
    lNote.textContent = "Nota destacada / Assert QA (opcional)";
    const iNote = document.createElement("input");
    iNote.type = "text";
    iNote.className = "step-note-input";
    iNote.value = st.highlight_note || "";
    fNote.append(lNote, iNote);

    grid.append(fTitle, fNote);

    const fBody = document.createElement("div");
    fBody.className = "field-group";
    const lBody = document.createElement("label");
    lBody.textContent = "Descripción / explicación para la audiencia";
    const tBody = document.createElement("textarea");
    tBody.className = "step-body-input";
    tBody.value = st.body || "";
    fBody.append(lBody, tBody);

    card.append(head, grid, fBody);
    list.appendChild(card);
  }
}

function showEditorFeedback(msg, isError = false) {
  const el = $("editor-feedback");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.hidden = false;
}

async function saveCurrentAnnotations() {
  if (!state.editorData) {
    showEditorFeedback("Selecciona un escenario primero.", true);
    return;
  }
  const purposeId = $("editor-purpose-select").value || "end_user";
  const steps = Array.from(document.querySelectorAll(".step-editor-card")).map((card) => ({
    step_index: Number(card.dataset.stepIndex),
    step_signature: card.dataset.stepSignature || "",
    title: card.querySelector(".step-title-input").value.trim(),
    body: card.querySelector(".step-body-input").value.trim(),
    highlight_note: card.querySelector(".step-note-input").value.trim(),
    enabled: card.querySelector(".step-enabled-chk").checked,
  }));

  try {
    const res = await apiJson(
      `/api/annotations/${encodeURIComponent(state.editorData.scenario_key)}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          purpose_id: purposeId,
          intro_title: $("editor-intro-title").value.trim(),
          intro_body: $("editor-intro-body").value.trim(),
          steps,
        }),
      }
    );
    state.editorData.annotations_by_purpose[purposeId] = res.resolved;
    state.catalog = await apiJson("/api/catalog");
    renderCatalog();
    showEditorFeedback("Textos explicativos guardados correctamente.");
  } catch (err) {
    showEditorFeedback(err.message, true);
  }
}

/* ---------------- Execution & Live Monitor ---------------- */

function stopLiveStream() {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
  if (state.frameTimer) {
    clearInterval(state.frameTimer);
    state.frameTimer = null;
  }
}

function appendTimelineItem(evt) {
  const list = $("live-steps-timeline");
  const key = `${evt.scenario_idx}-${evt.step_index}`;
  let li = list.querySelector(`[data-key="${key}"]`);
  if (!li) {
    li = document.createElement("li");
    li.className = "timeline-item";
    li.dataset.key = key;
    list.appendChild(li);
  }
  if (evt.type === "step_started") {
    li.className = "timeline-item is-running";
    li.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = `⏳ ${evt.keyword} ${evt.name}`;
    li.appendChild(strong);
    $("live-caption-title").textContent = evt.caption_title || `${evt.keyword} ${evt.name}`;
    $("live-caption-body").textContent = evt.caption_body || "";
  } else if (evt.type === "step_passed") {
    li.className = "timeline-item is-passed";
    li.textContent = `✅ ${evt.keyword} ${evt.name} (${evt.duration_ms} ms)`;
  } else if (evt.type === "step_failed") {
    li.className = "timeline-item is-failed";
    li.textContent = `❌ ${evt.keyword} ${evt.name} — ${evt.error || "Error"}`;
  }
  list.scrollTop = list.scrollHeight;
}

async function startRun(explicitKeys = null) {
  const keys = explicitKeys || Array.from(state.selectedKeys);
  if (keys.length === 0) {
    $("run-status-text").textContent = "Selecciona al menos un escenario en el panel izquierdo.";
    return;
  }
  stopLiveStream();
  $("live-steps-timeline").innerHTML = "";
  $("live-frame-empty").hidden = false;
  $("live-frame-img").hidden = true;

  const payload = {
    scenario_keys: keys,
    purpose_id: $("run-purpose-select").value || "end_user",
    speed: {
      preset: getActivePreset(),
      slow_mo_ms: Number($("slider-slowmo").value),
      step_pause_ms: Number($("slider-pause").value),
      video_speed_factor: Number($("slider-video-speed").value),
    },
    record_video: $("opt-record-video").checked,
    burn_captions: $("opt-burn-captions").checked,
    caption_layout: $("caption-layout-select").value,
    headed: $("opt-headed").checked,
    include_ignored: $("opt-include-ignored").checked,
    video_width: state.info?.default_video_width || 1280,
    video_height: state.info?.default_video_height || 800,
  };

  try {
    const run = await apiJson("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.activeRunId = run.run_id;
    $("live-run-id").textContent = run.run_id;
    $("start-run-btn").disabled = true;
    $("stop-run-btn").disabled = false;
    $("run-status-text").textContent = "Ejecutando y grabando…";

    state.frameTimer = setInterval(() => {
      if (!state.activeRunId) return;
      const img = $("live-frame-img");
      const nextSrc = `/api/runs/${encodeURIComponent(state.activeRunId)}/live-frame?t=${Date.now()}`;
      const probe = new Image();
      probe.onload = () => {
        img.src = nextSrc;
        img.hidden = false;
        $("live-frame-empty").hidden = true;
      };
      probe.src = nextSrc;
    }, 600);

    const es = new EventSource(`/api/runs/${encodeURIComponent(run.run_id)}/events`);
    state.eventSource = es;
    es.onmessage = async (msg) => {
      const evt = JSON.parse(msg.data);
      if (evt.type === "scenario_started") {
        $("live-scenario-label").textContent = evt.tc_id
          ? `${evt.tc_id} — ${evt.scenario_name}`
          : evt.scenario_name;
      } else if (
        evt.type === "step_started" ||
        evt.type === "step_passed" ||
        evt.type === "step_failed"
      ) {
        appendTimelineItem(evt);
      } else if (evt.type === "scenario_finished") {
        $("run-status-text").textContent = `Escenario finalizado (${evt.status}) • ${evt.duration_sec}s`;
      } else if (evt.type === "run_closed" || evt.type === "stream_eof") {
        stopLiveStream();
        $("start-run-btn").disabled = false;
        $("stop-run-btn").disabled = true;
        $("run-status-text").textContent =
          evt.status === "passed"
            ? "✅ Ejecución completada y video listo."
            : `Ejecución finalizada: ${evt.status || "completa"}`;
        await loadRuns();
        if (evt.run_id && state.runs.length > 0) {
          const found = state.runs.find((r) => r.run_id === evt.run_id);
          if (found && found.scenarios && found.scenarios.length > 0) {
            selectRecordedScenario(found, found.scenarios[0]);
          }
        }
      }
    };
  } catch (err) {
    $("run-status-text").textContent = `Error: ${err.message}`;
  }
}

/* ---------------- Recordings & Video Player ---------------- */

function parseVttCues(text) {
  const cues = [];
  const blocks = (text || "").replace(/\r/g, "").split("\n\n");
  const parseTime = (s) => {
    const m = s.match(/(\d+):(\d+):(\d+)\.(\d+)/);
    if (!m) return 0;
    return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000;
  };
  for (const b of blocks) {
    const lines = b.trim().split("\n");
    const tsIdx = lines.findIndex((l) => l.includes("-->"));
    if (tsIdx === -1) continue;
    const [a, c] = lines[tsIdx].split("-->").map((x) => parseTime(x.trim()));
    const bodyLines = lines.slice(tsIdx + 1);
    cues.push({
      start: a,
      end: c,
      title: bodyLines[0] || "",
      body: bodyLines.slice(1).join(" "),
    });
  }
  return cues;
}

async function loadRuns() {
  state.runs = await apiJson("/api/runs");
  const list = $("runs-list");
  list.innerHTML = "";
  if (state.runs.length === 0) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "Todavía no hay grabaciones guardadas.";
    list.appendChild(empty);
    return;
  }

  for (const run of state.runs) {
    const box = document.createElement("div");
    box.className = "run-entry";

    const head = document.createElement("div");
    head.className = "run-entry-head";
    const statusIcon = run.status === "passed" ? "✅" : run.status === "running" ? "⏳" : "⚠️";
    const lbl = document.createElement("span");
    lbl.textContent = `${statusIcon} ${run.run_id}`;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn-link";
    del.textContent = "Borrar";
    del.addEventListener("click", async () => {
      await apiJson(`/api/runs/${encodeURIComponent(run.run_id)}`, { method: "DELETE" });
      await loadRuns();
    });
    head.append(lbl, del);
    box.appendChild(head);

    const meta = document.createElement("div");
    meta.className = "muted";
    const sp = run.speed || {};
    meta.textContent = `slow_mo ${sp.slow_mo_ms ?? 0}ms • pausa ${sp.step_pause_ms ?? 0}ms`;
    box.appendChild(meta);

    for (const sc of run.scenarios || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "run-scen-btn";
      if (
        state.selectedRun?.run_id === run.run_id &&
        state.selectedScenario?.index === sc.index
      ) {
        btn.classList.add("is-active");
      }
      const scIcon = sc.status === "passed" ? "🎬" : "❌";
      btn.textContent = `${scIcon} ${sc.tc_id ? `${sc.tc_id} — ` : ""}${sc.scenario_name} (${sc.duration_sec || 0}s)`;
      btn.addEventListener("click", () => selectRecordedScenario(run, sc));
      box.appendChild(btn);
    }

    list.appendChild(box);
  }
}

async function selectRecordedScenario(run, sc) {
  state.selectedRun = run;
  state.selectedScenario = sc;
  $("reexport-mp4-btn").disabled = !sc.raw_video_rel;
  $("export-status-text").textContent = "";
  $("player-title").textContent = sc.tc_id
    ? `${sc.tc_id} — ${sc.scenario_name}`
    : sc.scenario_name;
  $("player-meta").textContent = `Ejecución ${run.run_id} • Estado: ${sc.status} • Duración: ${sc.duration_sec || 0}s`;
  await updatePlayerSource();
  renderChapters(run, sc);
  loadRuns();
}

async function updatePlayerSource() {
  const run = state.selectedRun;
  const sc = state.selectedScenario;
  if (!run || !sc) return;

  const video = $("studio-video");
  const mode = $("player-mode-select").value;
  const purposeId = $("player-purpose-select").value || "end_user";
  const purpose = getPurpose(purposeId);

  const exportRel = (sc.exports || {})[purposeId] || "";
  const trackRel = (sc.tracks || {})[purposeId] || "";
  const rawRel = sc.raw_video_rel || "";

  // Remove old tracks
  video.querySelectorAll("track").forEach((t) => t.remove());

  const mp4Link = $("download-mp4-link");
  if (exportRel) {
    mp4Link.href = `/api/runs/${encodeURIComponent(run.run_id)}/media/${exportRel}`;
    mp4Link.hidden = false;
  } else {
    mp4Link.hidden = true;
  }
  const vttLink = $("download-vtt-link");
  if (trackRel) {
    vttLink.href = `/api/runs/${encodeURIComponent(run.run_id)}/media/${trackRel}`;
    vttLink.hidden = false;
  } else {
    vttLink.hidden = true;
  }
  const webmLink = $("download-webm-link");
  if (rawRel) {
    webmLink.href = `/api/runs/${encodeURIComponent(run.run_id)}/media/${rawRel}`;
    webmLink.hidden = false;
  } else {
    webmLink.hidden = true;
  }

  state.playerVttCues = [];
  if (trackRel) {
    try {
      const resp = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/media/${trackRel}`);
      if (resp.ok) {
        state.playerVttCues = parseVttCues(await resp.text());
      }
    } catch {
      state.playerVttCues = [];
    }
  }

  if (mode === "mp4" && exportRel) {
    video.src = `/api/runs/${encodeURIComponent(run.run_id)}/media/${exportRel}`;
    $("interactive-caption-bar").hidden = true;
  } else if (rawRel) {
    video.src = `/api/runs/${encodeURIComponent(run.run_id)}/media/${rawRel}`;
    if (trackRel) {
      const tr = document.createElement("track");
      tr.kind = "captions";
      tr.label = purpose.label;
      tr.srclang = "es";
      tr.default = true;
      tr.src = `/api/runs/${encodeURIComponent(run.run_id)}/media/${trackRel}`;
      video.appendChild(tr);
    }
    $("player-caption-badge").textContent = purpose.badge_text;
    $("player-caption-badge").style.background = purpose.accent_color;
    $("interactive-caption-bar").style.borderTopColor = purpose.accent_color;
    $("interactive-caption-bar").hidden = false;
  } else {
    video.removeAttribute("src");
    $("interactive-caption-bar").hidden = true;
  }
  video.playbackRate = Number($("player-rate-select").value || "1");
}

function renderChapters(run, sc) {
  const grid = $("player-chapters-list");
  grid.innerHTML = "";
  const video = $("studio-video");
  for (const st of sc.steps || []) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "chapter-card";
    if (st.screenshot_rel) {
      const img = document.createElement("img");
      img.src = `/api/runs/${encodeURIComponent(run.run_id)}/media/${st.screenshot_rel}`;
      img.alt = `${st.keyword} ${st.name}`;
      img.loading = "lazy";
      card.appendChild(img);
    }
    const ts = document.createElement("span");
    ts.className = "chapter-time";
    ts.textContent = `${Number(st.start_sec || 0).toFixed(1)}s • ${st.keyword}`;
    const txt = document.createElement("span");
    txt.textContent = st.name;
    card.append(ts, txt);
    card.addEventListener("click", () => {
      video.currentTime = Number(st.start_sec || 0);
      video.play().catch(() => {});
    });
    grid.appendChild(card);
  }
}

/* ---------------- Boot & Events ---------------- */

function wireDialogLightDismissFallback() {
  if ("closedBy" in HTMLDialogElement.prototype) return;
  document.querySelectorAll('dialog[closedby="any"]').forEach((dialog) => {
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      const inside =
        r.top <= event.clientY &&
        event.clientY <= r.top + r.height &&
        r.left <= event.clientX &&
        event.clientX <= r.left + r.width;
      if (!inside) dialog.close();
    });
  });
}

async function init() {
  wireDialogLightDismissFallback();

  // Accessible tabs + hidden="until-found" find-in-page sync
  document.querySelectorAll('[role="tab"]').forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });
  document.querySelectorAll('[role="tabpanel"]').forEach((panel) => {
    panel.addEventListener("beforematch", () => {
      const tabName = panel.id.replace("panel-", "");
      switchTab(tabName);
    });
  });

  // Load studio info, purposes, catalog, and runs
  const [info, purposes, catalog] = await Promise.all([
    apiJson("/api/studio/info"),
    apiJson("/api/purposes"),
    apiJson("/api/catalog"),
  ]);
  state.info = info;
  state.purposes = purposes;
  state.catalog = catalog;

  $("project-subtitle").textContent = `${info.project_name} • ${info.features_dir}`;
  const ff = $("ffmpeg-badge");
  ff.textContent = info.ffmpeg_available ? "FFmpeg OK (MP4 Burn-in)" : "Sin FFmpeg (solo WebM/VTT)";
  ff.classList.add(info.ffmpeg_available ? "ok" : "warn");
  $("catalog-stats-pill").textContent = `${catalog.total_scenarios} escenarios • ${catalog.total_features} features`;
  if (!info.headed_available) {
    $("headed-note").textContent = "(sin DISPLAY en este entorno)";
  }

  renderPurposeSelects();
  renderRoleFilters();
  renderCatalog();
  updateSpeedOutputs();
  await loadRuns();

  // Select first non-ignored scenario for editor preview convenience
  const firstScen = catalog.features.flatMap((f) => f.scenarios).find((s) => !s.is_ignored);
  if (firstScen) {
    state.focusedKey = firstScen.scenario_key;
    state.editorData = await apiJson(`/api/annotations/${encodeURIComponent(firstScen.scenario_key)}`);
    renderEditor();
  }

  // Controls
  $("scenario-search").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderCatalog();
  });
  $("tag-filter-select").addEventListener("change", (e) => {
    state.tagFilter = e.target.value;
    renderCatalog();
  });
  $("show-ignored-chk").addEventListener("change", (e) => {
    state.showIgnored = e.target.checked;
    renderCatalog();
  });
  $("select-visible-btn").addEventListener("click", () => {
    for (const f of getFilteredFeatures()) {
      for (const s of f.scenarios) state.selectedKeys.add(s.scenario_key);
    }
    updateSelectionLabel();
    renderCatalog();
  });
  $("clear-selection-btn").addEventListener("click", () => {
    state.selectedKeys.clear();
    updateSelectionLabel();
    renderCatalog();
  });

  $("run-purpose-select").addEventListener("change", () => {
    renderPurposeSelects();
    renderCatalog();
  });
  $("editor-purpose-select").addEventListener("change", renderEditor);
  $("reset-draft-btn").addEventListener("click", async () => {
    if (!state.editorData) return;
    state.editorData = await apiJson(`/api/annotations/${encodeURIComponent(state.editorData.scenario_key)}`);
    renderEditor();
    showEditorFeedback("Vista recargada con los últimos valores guardados.");
  });
  $("save-annotations-btn").addEventListener("click", saveCurrentAnnotations);
  $("record-current-btn").addEventListener("click", async () => {
    if (!state.editorData) return;
    await saveCurrentAnnotations();
    $("run-purpose-select").value = $("editor-purpose-select").value;
    renderPurposeSelects();
    switchTab("run");
    await startRun([state.editorData.scenario_key]);
  });

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applySpeedPreset(btn.dataset.preset));
  });
  ["slider-slowmo", "slider-pause", "slider-video-speed"].forEach((id) => {
    $(id).addEventListener("input", () => {
      document.querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("is-active"));
      updateSpeedOutputs();
    });
  });

  $("start-run-btn").addEventListener("click", () => startRun());
  $("stop-run-btn").addEventListener("click", async () => {
    if (!state.activeRunId) return;
    await apiJson(`/api/runs/${encodeURIComponent(state.activeRunId)}/stop`, { method: "POST" });
  });

  $("refresh-runs-btn").addEventListener("click", loadRuns);
  $("player-mode-select").addEventListener("change", updatePlayerSource);
  $("player-purpose-select").addEventListener("change", updatePlayerSource);
  $("player-rate-select").addEventListener("change", (e) => {
    $("studio-video").playbackRate = Number(e.target.value || "1");
  });

  $("studio-video").addEventListener("timeupdate", () => {
    const t = $("studio-video").currentTime;
    const cue = state.playerVttCues.find((c) => t >= c.start && t <= c.end);
    if (cue) {
      $("player-caption-title").textContent = cue.title;
      $("player-caption-body").textContent = cue.body;
    }
  });

  $("reexport-mp4-btn").addEventListener("click", async () => {
    if (!state.selectedRun || !state.selectedScenario) return;
    const purposeId = $("player-purpose-select").value || "end_user";
    $("export-status-text").textContent = "Renderizando MP4 con textos actuales…";
    try {
      const res = await apiJson(
        `/api/runs/${encodeURIComponent(state.selectedRun.run_id)}/scenarios/${state.selectedScenario.index}/export`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            purpose_id: purposeId,
            caption_layout: $("caption-layout-select").value,
            video_speed_factor: Number($("slider-video-speed").value),
          }),
        }
      );
      state.selectedScenario = res.scenario;
      $("player-mode-select").value = "mp4";
      await updatePlayerSource();
      $("export-status-text").textContent = res.export_rel
        ? "✅ MP4 renderizado."
        : "⚠️ FFmpeg no disponible (WebVTT actualizado).";
    } catch (err) {
      $("export-status-text").textContent = `Error: ${err.message}`;
    }
  });

  // Purposes Modal Dialog
  const dlg = $("purposes-dialog");
  $("open-purposes-btn").addEventListener("click", () => {
    renderPurposesModalList();
    dlg.showModal();
  });
  $("new-purpose-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const profile = {
      id: $("purpose-id-input").value.trim(),
      label: $("purpose-label-input").value.trim(),
      badge_text: $("purpose-badge-input").value.trim(),
      accent_color: $("purpose-color-input").value,
      description: $("purpose-desc-input").value.trim(),
    };
    await apiJson("/api/purposes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(profile),
    });
    state.purposes = await apiJson("/api/purposes");
    renderPurposeSelects();
    renderPurposesModalList();
    e.target.reset();
    $("purpose-color-input").value = "#38bdf8";
  });
}

init().catch((err) => {
  $("project-subtitle").textContent = `Error inicializando Studio: ${err.message}`;
});
