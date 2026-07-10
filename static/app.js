const state = { pipelines: [], profiles: [], approvals: [], logs: [], settings: {}, runtime: {}, selected: new Set(), editingId: null, logPipelineId: null, importFile: null };

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const escapeHtml = (value = "") => String(value).replace(/[&<>'"]/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
const statusLabels = { draft:"Chưa chạy", ready:"Sẵn sàng", running:"Đang chạy", paused:"Tạm dừng", waiting_approval:"Chờ duyệt", success:"Thành công", partial_success:"Một phần", failed:"Thất bại", stopped:"Đã dừng" };
const icons = { shield:"◆", trash:"×", edit:"✎", play:"▶", zap:"⚡", square:"■", book:"▤", layout:"▦", activity:"⌁", settings:"⚙", package:"⬡", search:"⌕", inbox:"▣", plus:"＋", "refresh-cw":"↻", "user-plus":"♙", "log-in":"↪", "git-branch":"⑂", "check-circle":"✓", "life-buoy":"◎", lock:"◇", eye:"◉", "file-text":"▤", cpu:"⌘", moon:"◒", save:"✓", download:"⇩", upload:"⇧", "file-json":"{}", terminal:">_", x:"×", "alert-triangle":"!", users:"♟" };

function applyIcons() { $$('[data-icon]').forEach(node => { const name = node.dataset.icon; if (!node.dataset.ready) { node.textContent = icons[name] || "•"; node.dataset.ready = "1"; } }); }

async function api(path, options = {}) {
  const response = await fetch(path, { headers: options.body instanceof FormData ? {} : {"Content-Type":"application/json", ...(options.headers || {})}, ...options });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try { const body = await response.json(); detail = body.detail || detail; } catch {}
    throw new Error(detail);
  }
  if (response.status === 204) return null;
  return response.json();
}

function toast(message, type = "success") {
  const node = document.createElement("div"); node.className = `toast ${type}`; node.textContent = message;
  $("#toast-region").append(node); setTimeout(() => node.remove(), 4200);
}

function openDialog(selector) { const dialog = $(selector); if (!dialog.open) dialog.showModal(); }
function closeDialog(dialog) { if (dialog?.open) dialog.close(); }
function confirmAction(title, message, danger = true) {
  return new Promise(resolve => {
    $("#confirm-title").textContent = title; $("#confirm-message").textContent = message;
    $("#confirm-accept").className = `btn ${danger ? "btn-danger" : "btn-primary"}`;
    openDialog("#confirm-dialog");
    const done = value => { closeDialog($("#confirm-dialog")); resolve(value); };
    $("#confirm-accept").onclick = () => done(true); $("#confirm-cancel").onclick = () => done(false);
  });
}

async function refreshState(silent = false) {
  try {
    const data = await api("/api/state"); Object.assign(state, data);
    renderAll();
  } catch (error) { if (!silent) toast(error.message, "error"); }
}

function renderAll() {
  renderRuntime(); renderPipelines(); renderProfiles(); renderApprovals(); renderLogs(); renderFlow(); fillSettings(); applyIcons();
}

function renderRuntime() {
  const runtime = state.runtime || {}; const running = runtime.running_count || 0;
  $("#runtime-text").textContent = runtime.kill_switch ? "Đã dừng khẩn cấp" : running ? `${running} đang chạy` : "Sẵn sàng";
  $("#runtime-dot").className = `pulse-dot ${runtime.kill_switch ? "is-stop" : running ? "is-running" : "is-idle"}`;
  $("#profile-count").textContent = state.profiles.filter(item => item.enabled).length;
  $("#approval-count").textContent = state.approvals.filter(item => item.status === "pending").length;
  $("#approval-drawer-count").textContent = state.approvals.filter(item => item.status === "pending").length;
  $("#stat-running").textContent = running;
  $("#stat-approval").textContent = state.approvals.filter(item => item.status === "pending").length;
  $("#stat-success").textContent = state.pipelines.filter(item => item.status === "success").length;
  $("#stat-failed").textContent = state.pipelines.filter(item => ["failed","partial_success"].includes(item.status)).length;
}

function filteredPipelines() {
  const query = $("#pipeline-search").value.trim().toLowerCase(); const status = $("#status-filter").value;
  return state.pipelines.filter(item => (!status || item.status === status) && (!query || `${item.account_profile} ${item.keywords.join(" ")} ${item.content_template}`.toLowerCase().includes(query)));
}

function renderPipelines() {
  const rows = filteredPipelines(); const body = $("#pipeline-tbody");
  $("#pipeline-meta").textContent = `${rows.length} / ${state.pipelines.length} pipeline`;
  $("#pipeline-empty").hidden = state.pipelines.length !== 0; $(".table-scroll").hidden = state.pipelines.length === 0;
  body.innerHTML = rows.map(item => {
    const selected = state.selected.has(item.pipeline_id); const running = item.status === "running"; const paused = item.status === "paused";
    return `<tr data-id="${item.pipeline_id}">
      <td class="check-column"><label class="custom-check"><input class="row-check" type="checkbox" ${selected ? "checked" : ""}><span></span></label></td>
      <td><div class="account-cell"><strong>${escapeHtml(item.account_profile)}</strong><small>@${escapeHtml(item.expected_username)}</small></div></td>
      <td class="editable-keywords" contenteditable="${!running}"><div class="keyword-list">${item.keywords.map(k => `<span class="keyword-chip">${escapeHtml(k)}</span>`).join("") || '<span class="muted">Chưa cấu hình</span>'}</div></td>
      <td class="draft-cell editable-template" contenteditable="${!running}">${escapeHtml(item.content_template || "Chưa có template")}</td>
      <td class="editable-schedule" contenteditable="${!running}">${escapeHtml(item.schedule || "manual")}</td>
      <td class="number-column editable-target" contenteditable="${!running}"><strong>${item.target_count}</strong><br><small class="muted">${item.processed_count} đã xử lý</small></td>
      <td><span class="status-pill ${item.status}">${statusLabels[item.status] || item.status}</span>${item.last_error ? `<div class="log-error" title="${escapeHtml(item.last_error)}">Có lỗi</div>` : ""}</td>
      <td><div class="row-actions">
        ${running ? `<button class="row-action" data-action="pause">Pause</button><button class="row-action danger" data-action="stop">Stop</button>` : paused ? `<button class="row-action primary" data-action="resume">Resume</button><button class="row-action danger" data-action="stop">Stop</button>` : `<button class="row-action primary" data-action="run">Chạy</button>`}
        ${["failed","stopped"].includes(item.status) ? `<button class="row-action" data-action="retry">Retry</button>` : ""}
        <button class="row-action" data-action="logs">Log</button><button class="row-action" data-action="approvals">Duyệt</button>
        <button class="row-action" data-action="duplicate">Nhân bản</button><button class="row-action danger" data-action="delete">Xóa</button>
      </div></td></tr>`;
  }).join("");
  updateBulkBar();
}

function updateBulkBar() { const count = state.selected.size; $("#bulk-bar").hidden = !count; $("#selected-count").textContent = count; }

async function inlineSave(cell, field, transform = value => value) {
  const id = cell.closest("tr").dataset.id; const pipeline = state.pipelines.find(item => item.pipeline_id === id); if (!pipeline) return;
  let value = cell.innerText.trim();
  try { await api(`/api/pipelines/${id}`, { method:"PATCH", body:JSON.stringify({[field]: transform(value)}) }); toast("Đã lưu chỉnh sửa"); await refreshState(true); } catch (error) { toast(error.message, "error"); renderPipelines(); }
}

function renderProfiles() {
  $("#profile-list-note").textContent = `${state.profiles.length} profile đã phân quyền`;
  $("#profile-list").innerHTML = state.profiles.map(profile => `<article class="profile-item" data-profile-id="${profile.id}"><div><strong>${escapeHtml(profile.profile_name)}</strong><p>@${escapeHtml(profile.expected_username)}</p><p>${escapeHtml(profile.profile_dir)}</p><span class="status-pill ${profile.status === "verified" ? "success" : ""}">${escapeHtml(profile.status)}</span></div><div class="profile-actions"><button class="row-action primary" data-profile-action="login">Login</button>${profile.status === "login_pending" ? `<button class="row-action" data-profile-action="confirm">Xác nhận</button><button class="row-action danger" data-profile-action="cancel">Hủy</button>` : ""}<button class="row-action" data-profile-action="toggle">${profile.enabled ? "Tắt" : "Bật"}</button><button class="row-action danger" data-profile-action="delete">Xóa</button></div></article>`).join("") || `<div class="empty-state"><h3>Chưa có profile</h3><p>Thêm profile ở biểu mẫu bên trái.</p></div>`;
  const select = $("#pipeline-profile-select"); const current = select.value;
  select.innerHTML = `<option value="">Chọn profile…</option>` + state.profiles.filter(p => p.enabled).map(p => `<option value="${escapeHtml(p.profile_name)}" data-username="${escapeHtml(p.expected_username)}">${escapeHtml(p.profile_name)} — @${escapeHtml(p.expected_username)}</option>`).join(""); select.value = current;
}

function renderApprovals() {
  const pipelineFilter = $("#approval-drawer").dataset.pipelineId || "";
  const items = state.approvals.filter(item => !pipelineFilter || item.pipeline_id === pipelineFilter);
  $("#approval-list").innerHTML = items.map(item => {
    const draft = item.edited_draft || item.draft; const canPublish = item.status === "approved";
    const context = (item.context_chain || []).map(entry => `<li>${escapeHtml(entry.text || JSON.stringify(entry))}</li>`).join("");
    return `<article class="approval-card" data-approval-id="${item.id}"><div class="approval-card-header"><div><h3>${escapeHtml(item.account)} · @${escapeHtml(item.author_username)}</h3><span class="status-pill ${item.status}">${escapeHtml(item.status)}</span></div><strong>${Math.round(item.confidence*100)}%</strong></div><p><a href="${escapeHtml(item.post_url)}" target="_blank" rel="noopener">Mở bài gốc ↗</a></p><p>${escapeHtml(item.source_text)}</p>${context ? `<details><summary>Context chain</summary><ol>${context}</ol></details>` : ""}<div class="risk-list">${(item.risk_flags || []).map(flag => `<span class="risk-chip">${escapeHtml(flag)}</span>`).join("") || '<span class="muted">Không có risk flag</span>'}</div><p>${escapeHtml(item.reason)}</p><label class="field"><span>Draft đề xuất</span><textarea class="approval-draft" ${["published","rejected","skipped"].includes(item.status) ? "disabled" : ""}>${escapeHtml(draft)}</textarea></label><div class="approval-actions">${["pending","approved"].includes(item.status) ? `<button class="btn btn-small btn-quiet" data-approval-action="edit">Lưu chỉnh sửa</button>` : ""}${item.status === "pending" ? `<button class="btn btn-small btn-primary" data-approval-action="approve">Approve</button><button class="btn btn-small btn-danger-ghost" data-approval-action="reject">Reject</button><button class="btn btn-small btn-quiet" data-approval-action="skip">Skip</button>` : ""}${canPublish ? `<button class="btn btn-small btn-primary" data-approval-action="publish">Đăng đã duyệt</button>` : ""}<a class="btn btn-small btn-quiet" href="${escapeHtml(item.post_url)}" target="_blank" rel="noopener">Open in browser</a></div></article>`;
  }).join("") || `<div class="empty-state"><h3>Không có nội dung chờ duyệt</h3><p>Draft từ pipeline sẽ xuất hiện tại đây.</p></div>`;
}

function renderLogs() {
  const query = $("#log-search")?.value.trim().toLowerCase() || ""; const items = state.logs.filter(item => (!state.logPipelineId || item.pipeline_id === state.logPipelineId) && (!query || JSON.stringify(item).toLowerCase().includes(query)));
  $("#log-stream").innerHTML = items.map(item => `<article class="log-item"><time>${escapeHtml(new Date(item.timestamp).toLocaleString("vi-VN"))}</time><span class="log-account">${escapeHtml(item.account || "system")} · ${escapeHtml(item.step)}</span><div class="${item.error ? "log-error" : ""}">${escapeHtml(item.error || item.result || item.decision || "—")}${item.url ? `<br><a href="${escapeHtml(item.url)}" target="_blank" rel="noopener">${escapeHtml(item.url)}</a>` : ""}</div></article>`).join("") || `<div class="empty-state"><p>Chưa có log.</p></div>`;
}

function renderFlow() {
  const active = Object.values(state.runtime.active || {});
  $("#flow-list").innerHTML = active.map(item => `<article class="flow-item"><div><strong>${escapeHtml(item.account || "Đang xếp hàng")}</strong><p>${escapeHtml(item.pipeline_id.slice(0,8))}</p></div><div><strong>${escapeHtml(item.step || "queued")}</strong><p>Keyword: ${escapeHtml(item.keyword || "—")}</p><p>URL: ${escapeHtml(item.url || "—")}</p>${item.step === "manual_account_confirmation" ? `<button class="btn btn-small btn-primary" data-confirm-pipeline="${item.pipeline_id}" data-expected="${escapeHtml(item.expected_username || "")}">Xác nhận account</button>` : ""}</div><div><span class="status-pill running">${escapeHtml(item.ai_decision || "processing")}</span><p>Retry: ${item.retry_count || 0}</p></div></article>`).join("") || `<div class="empty-state"><h3>Runtime đang rảnh</h3><p>Chạy một pipeline để xem live step tại đây.</p></div>`;
}

function fillSettings() {
  const form = $("#settings-form"); if (!form || form.dataset.dirty === "1") return;
  const map = { concurrency_limit:"concurrency_limit", retry_limit:"max_retries", step_timeout_seconds:"request_timeout_seconds", daily_rate_budget:"rate_budget_per_hour", risk_threshold:"risk_threshold", auto_action_confidence:"auto_action_confidence" };
  Object.entries(map).forEach(([name,key]) => { if (form.elements[name] && state.settings[key] !== undefined) form.elements[name].value = state.settings[key]; });
  form.elements.allowed_domains.value = (state.settings.allowed_domains || []).join("\n");
  form.elements.ai_provider.value = state.settings.ai_provider || "rules";
  form.elements.enable_own_post_writes.checked = Boolean(state.settings.enable_own_post_writes);
  const quiet = String(state.settings.quiet_hours || "23:00-07:00").split("-"); form.elements.quiet_hours_start.value = quiet[0] || "23:00"; form.elements.quiet_hours_end.value = quiet[1] || "07:00";
}

function openPipelineModal(pipeline = null) {
  state.editingId = pipeline?.pipeline_id || null; const form = $("#pipeline-form"); form.reset(); renderProfiles();
  $("#pipeline-modal-title").textContent = pipeline ? "Chỉnh sửa pipeline" : "Thêm bản ghi"; $("#pipeline-modal-eyebrow").textContent = pipeline ? "EDIT PIPELINE" : "PIPELINE MỚI";
  if (pipeline) { for (const [key,value] of Object.entries(pipeline)) if (form.elements[key]) form.elements[key].value = Array.isArray(value) ? value.join(", ") : value; }
  openDialog("#pipeline-modal");
}

async function handleRowAction(button) {
  const row = button.closest("tr"), id = row.dataset.id, action = button.dataset.action;
  try {
    if (["run","pause","resume","stop","retry"].includes(action)) { await api(`/api/pipelines/${id}/${action}`, {method:"POST"}); toast(`Đã gửi lệnh ${action}`); }
    else if (action === "duplicate") { await api(`/api/pipelines/${id}/duplicate`, {method:"POST"}); toast("Đã nhân bản pipeline"); }
    else if (action === "delete") { if (await confirmAction("Xóa pipeline?", "Lịch sử candidate, approval và execution của pipeline này cũng sẽ bị xóa.")) await api(`/api/pipelines/${id}`, {method:"DELETE"}); }
    else if (action === "logs") { state.logPipelineId = id; $("#log-drawer-subtitle").textContent = `Pipeline ${id.slice(0,8)}`; openDialog("#log-drawer"); }
    else if (action === "approvals") { $("#approval-drawer").dataset.pipelineId = id; renderApprovals(); openDialog("#approval-drawer"); }
    await refreshState(true);
  } catch (error) { toast(error.message, "error"); }
}

async function handleProfileAction(button) {
  const card = button.closest("[data-profile-id]"), id = card.dataset.profileId, action = button.dataset.profileAction, profile = state.profiles.find(p => p.id === id);
  try {
    if (action === "login") { await api(`/api/profiles/${id}/login/start`, {method:"POST"}); toast("Chrome đã mở. Login rồi bấm Xác nhận."); }
    if (action === "confirm") { const manual=window.prompt("Nhập username Threads đang thấy trong browser để xác nhận:", profile.expected_username); if(manual===null)return; await api(`/api/profiles/${id}/login/confirm`, {method:"POST",body:JSON.stringify({manual_username:manual})}); toast("Profile đã xác minh đúng username"); }
    if (action === "cancel") await api(`/api/profiles/${id}/login/cancel`, {method:"POST"});
    if (action === "toggle") await api(`/api/profiles/${id}`, {method:"PATCH", body:JSON.stringify({enabled:!profile.enabled})});
    if (action === "delete" && await confirmAction("Xóa mapping profile?", "Thư mục Chrome profile không bị xóa.")) await api(`/api/profiles/${id}`, {method:"DELETE"});
    await refreshState(true);
  } catch (error) { toast(error.message, "error"); }
}

async function handleApprovalAction(button) {
  const card = button.closest("[data-approval-id]"), id = card.dataset.approvalId, action = button.dataset.approvalAction, draft = $(".approval-draft", card).value;
  try {
    if (action === "edit") await api(`/api/approvals/${id}/edit`, {method:"POST", body:JSON.stringify({draft})});
    if (action === "approve") await api(`/api/approvals/${id}/approve`, {method:"POST", body:JSON.stringify({draft})});
    if (action === "reject") await api(`/api/approvals/${id}/reject`, {method:"POST"});
    if (action === "skip") await api(`/api/approvals/${id}/skip`, {method:"POST"});
    if (action === "publish") { if (!await confirmAction("Đăng draft đã duyệt?", "Thao tác này sẽ đăng comment thật bằng account tương ứng.", false)) return; await api(`/api/approvals/${id}/publish`, {method:"POST"}); }
    toast(action === "publish" ? "Đã xuất bản" : "Đã cập nhật approval"); await refreshState(true);
  } catch (error) { toast(error.message, "error"); }
}

function bindEvents() {
  $$(".tab-button").forEach(button => button.addEventListener("click", () => switchTab(button.dataset.tab)));
  $$('[data-switch-tab]').forEach(button => button.addEventListener("click", () => switchTab(button.dataset.switchTab)));
  $$('[data-close-dialog]').forEach(button => button.addEventListener("click", () => closeDialog(button.closest("dialog"))));
  $$('[data-create-pipeline]').forEach(button => button.addEventListener("click", () => openPipelineModal()));
  $$('[data-open-profiles]').forEach(button => button.addEventListener("click", () => openDialog("#profile-modal")));
  $$('[data-open-approvals]').forEach(button => button.addEventListener("click", () => { delete $("#approval-drawer").dataset.pipelineId; renderApprovals(); openDialog("#approval-drawer"); }));
  $("#profile-button").onclick = () => openDialog("#profile-modal"); $("#create-pipeline-button").onclick = () => openPipelineModal(); $("#open-approvals-button").onclick = () => { delete $("#approval-drawer").dataset.pipelineId; renderApprovals(); openDialog("#approval-drawer"); };
  $("#pipeline-search").oninput = renderPipelines; $("#status-filter").onchange = renderPipelines; $("#refresh-button").onclick = () => refreshState(); $("#flow-refresh-button").onclick = () => refreshState(); $("#refresh-profiles-button").onclick = () => refreshState(); $("#refresh-logs-button").onclick = () => refreshState(); $("#refresh-approvals-button").onclick = () => refreshState();
  $("#pipeline-tbody").addEventListener("click", event => { const action = event.target.closest("[data-action]"); if (action) handleRowAction(action); const check = event.target.closest(".row-check"); if (check) { const id = check.closest("tr").dataset.id; check.checked ? state.selected.add(id) : state.selected.delete(id); updateBulkBar(); } });
  $("#pipeline-tbody").addEventListener("focusout", event => { const cell = event.target.closest("td[contenteditable='true']"); if (!cell) return; if (cell.classList.contains("editable-keywords")) inlineSave(cell,"keywords", value => value.split(/[,\n]/).map(v=>v.trim()).filter(Boolean)); if (cell.classList.contains("editable-template")) inlineSave(cell,"content_template"); if (cell.classList.contains("editable-schedule")) inlineSave(cell,"schedule"); if (cell.classList.contains("editable-target")) inlineSave(cell,"target_count", value => parseInt(value,10)||1); });
  $("#select-all").onchange = event => { filteredPipelines().forEach(item => event.target.checked ? state.selected.add(item.pipeline_id) : state.selected.delete(item.pipeline_id)); renderPipelines(); };
  $("#bulk-bar").onclick = event => { const action = event.target.closest("[data-bulk-action]")?.dataset.bulkAction; if (action === "clear") { state.selected.clear(); renderPipelines(); } if (action === "run") runSelected(); };
  $("#run-selected-button").onclick = runSelected; $("#run-all-button").onclick = async () => { state.runtime.kill_switch && await api("/api/runtime/reset",{method:"POST"}); await api("/api/pipelines/run-many",{method:"POST",body:JSON.stringify(state.pipelines.map(p=>p.pipeline_id))}); toast("Đã xếp hàng tất cả pipeline"); refreshState(true); };
  $("#stop-all-button").onclick = async () => { if (await confirmAction("Dừng toàn bộ?","Kill switch sẽ dừng gracefully mọi pipeline đang chạy.")) { await api("/api/runtime/stop-all",{method:"POST"}); toast("Đã bật kill switch"); refreshState(true); } };
  $("#edit-selected-button").onclick = () => { const item = state.pipelines.find(p => state.selected.has(p.pipeline_id)); if (!item || state.selected.size !== 1) return toast("Chọn đúng một pipeline để chỉnh sửa", "error"); openPipelineModal(item); };
  $("#pipeline-profile-select").onchange = event => { const option = event.target.selectedOptions[0]; if (option?.dataset.username) $("#pipeline-form").elements.expected_username.value = option.dataset.username; };
  $("#pipeline-form").onsubmit = async event => { event.preventDefault(); const data = Object.fromEntries(new FormData(event.target)); data.keywords = data.keywords.split(",").map(v=>v.trim()).filter(Boolean); data.source_urls=data.source_urls.split(/[\n,]/).map(v=>v.trim()).filter(Boolean); data.target_count=Number(data.target_count); data.status="ready"; try { await api(state.editingId ? `/api/pipelines/${state.editingId}` : "/api/pipelines",{method:state.editingId?"PATCH":"POST",body:JSON.stringify(data)}); closeDialog($("#pipeline-modal")); toast("Đã lưu pipeline"); await refreshState(true); } catch(error){toast(error.message,"error");} };
  $("#profile-form").onsubmit = async event => { event.preventDefault(); const form = event.target, data = Object.fromEntries(new FormData(form)); data.enabled=form.elements.enabled.checked; try { await api("/api/profiles",{method:"POST",body:JSON.stringify(data)}); form.reset(); form.elements.enabled.checked=true; toast("Đã thêm profile"); await refreshState(true); } catch(error){toast(error.message,"error");} };
  $("#profile-list").onclick = event => { const button=event.target.closest("[data-profile-action]"); if(button) handleProfileAction(button); };
  $("#approval-list").onclick = event => { const button=event.target.closest("[data-approval-action]"); if(button) handleApprovalAction(button); };
  $("#flow-list").onclick = async event => { const button=event.target.closest("[data-confirm-pipeline]"); if(!button)return; const manual=window.prompt("Nhập username Threads đang thấy trong cửa sổ browser:",button.dataset.expected); if(manual===null)return; try{await api(`/api/pipelines/${button.dataset.confirmPipeline}/confirm-account`,{method:"POST",body:JSON.stringify({manual_username:manual})});toast("Đã xác nhận account");}catch(error){toast(error.message,"error");} };
  $("#log-search").oninput=renderLogs; $("#open-all-logs-button").onclick=()=>{state.logPipelineId=null;$("#log-drawer-subtitle").textContent="Tất cả pipeline";openDialog("#log-drawer");};
  $("#settings-form").oninput=event=>event.currentTarget.dataset.dirty="1"; $("#settings-form").onsubmit=saveSettings;
  $("#export-package-button").onclick=()=>window.location.href="/api/package/export";
  $("#export-logs-button").onclick=()=>window.location.href="/api/logs/export";
  $("#backup-db-button").onclick=()=>window.location.href="/api/package/backup";
  $("#package-drop-zone").onclick=()=>$("#package-file-input").click(); $("#package-file-input").onchange=event=>selectImportFile(event.target.files[0]);
  $("#import-package-button").onclick=importPackage;
  $("#clear-config-button").onclick=async()=>{if(await confirmAction("Xóa toàn bộ config?","Pipeline, mapping, approvals và log sẽ bị xóa. Thư mục Chrome profile không bị xóa.")){try{await api("/api/config",{method:"DELETE"});state.selected.clear();toast("Đã xóa config");refreshState(true);}catch(error){toast(error.message,"error");}}};
}

function switchTab(name){ $$(".tab-button").forEach(b=>{const active=b.dataset.tab===name;b.classList.toggle("is-active",active);b.setAttribute("aria-selected",active)}); $$(".tab-panel").forEach(p=>{const active=p.dataset.panel===name;p.classList.toggle("is-active",active);p.hidden=!active}); }
async function runSelected(){ if(!state.selected.size)return toast("Chưa chọn pipeline","error"); try{if(state.runtime.kill_switch)await api("/api/runtime/reset",{method:"POST"});await api("/api/pipelines/run-many",{method:"POST",body:JSON.stringify([...state.selected])});toast("Đã xếp hàng pipeline đã chọn");refreshState(true);}catch(error){toast(error.message,"error");} }
async function saveSettings(event){event.preventDefault();const form=event.target;const values={concurrency_limit:Number(form.elements.concurrency_limit.value),max_retries:Number(form.elements.retry_limit.value),request_timeout_seconds:Number(form.elements.step_timeout_seconds.value),rate_budget_per_hour:Number(form.elements.daily_rate_budget.value),risk_threshold:Number(form.elements.risk_threshold.value),auto_action_confidence:Number(form.elements.auto_action_confidence.value),allowed_domains:form.elements.allowed_domains.value.split(/\n/).map(v=>v.trim()).filter(Boolean),quiet_hours:`${form.elements.quiet_hours_start.value}-${form.elements.quiet_hours_end.value}`,ai_provider:form.elements.ai_provider.value,enable_own_post_writes:form.elements.enable_own_post_writes.checked};try{await Promise.all(Object.entries(values).map(([key,value])=>api(`/api/settings/${key}`,{method:"PUT",body:JSON.stringify({value})})));form.dataset.dirty="0";toast("Đã lưu cấu hình");refreshState(true);}catch(error){toast(error.message,"error");}}
function selectImportFile(file){state.importFile=file||null;$("#package-file-name").textContent=file?.name||"Chưa chọn file";$("#import-package-button").disabled=!file;}
async function importPackage(){if(!state.importFile)return;const data=new FormData();data.append("file",state.importFile);try{const result=await api("/api/package/import",{method:"POST",body:data});toast(`Đã nhập ${result.profiles} profile, ${result.pipelines} pipeline`);selectImportFile(null);refreshState(true);}catch(error){toast(error.message,"error");}}

document.addEventListener("DOMContentLoaded", async () => { applyIcons(); bindEvents(); await refreshState(); setInterval(()=>refreshState(true),2500); });
