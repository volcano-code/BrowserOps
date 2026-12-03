const $ = (selector) => document.querySelector(selector);
const state = { customers: [], tickets: [], approvals: [], followups: [], view: "overview" };
// Session and CSRF state are memory-only. The server owns the HttpOnly cookie.
const session = {
  authenticated: false, mode: "secure", user: null, workspaces: [],
  workspaceId: null, role: null, csrf: null, generation: 0,
  controller: new AbortController()
};
const rolePermissions = {
  viewer: ["read"],
  operator: ["read", "agent.submit", "agent.cancel", "proposal.create"],
  approver: ["read", "approval.decide"],
  admin: ["read", "agent.submit", "agent.cancel", "proposal.create", "approval.decide", "members.manage", "audit.read"]
};
const can = (permission) => session.authenticated && (rolePermissions[session.role] || []).includes(permission);
const staleRequest = () => new DOMException("Workspace request was superseded", "AbortError");
const currentScope = (generation) => generation === session.generation && session.authenticated;
const agentView = {
  refresh: null, timer: null, detailId: null, detailVersion: 0,
  submission: null, cancelling: new Set(), listHtml: null, detailHtml: null, defaultInstruction: null
};

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
})[char]);

const api = async (path, options = {}, { unscoped = false } = {}) => {
  const generation = session.generation;
  if (!unscoped && (!session.authenticated || !session.workspaceId)) throw staleRequest();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (!unscoped && session.workspaceId) headers["X-Workspace-ID"] = session.workspaceId;
  if (!["GET", "HEAD"].includes((options.method || "GET").toUpperCase()) && session.csrf) {
    headers["X-CSRF-Token"] = session.csrf;
  }
  const response = await fetch(path, {
    ...options, headers, credentials: "same-origin", cache: "no-store",
    signal: session.controller.signal
  });
  const body = await response.json().catch(() => ({}));
  // Aborting alone is insufficient when a response already reached JavaScript.
  // Every response must also match the workspace generation that requested it.
  if (generation !== session.generation) throw staleRequest();
  if (!response.ok) {
    if (response.status === 401 && !unscoped) showLogin("Your session ended. Sign in again.");
    const error = new Error(body.detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return body;
};

function reportError(error) {
  if (error.name === "AbortError" || !session.authenticated) return;
  notice(error.message, true);
}

function clearWorkspace() {
  session.controller.abort();
  session.controller = new AbortController();
  session.generation += 1;
  window.clearTimeout(agentView.timer);
  window.clearTimeout(notice.timer);
  agentView.refresh = null;
  agentView.timer = null;
  agentView.detailId = null;
  agentView.detailVersion += 1;
  agentView.listHtml = null;
  agentView.detailHtml = null;
  agentView.submission = null;
  agentView.cancelling.clear();
  state.customers = [];
  state.tickets = [];
  state.approvals = [];
  state.followups = [];
  for (const id of ["overview-customer-rows", "customer-rows", "ticket-rows", "followup-rows", "approval-list", "overview-approvals", "overview-followups", "agent-run-list", "agent-detail-content", "member-rows", "audit-rows"]) {
    $(`#${id}`).replaceChildren();
  }
  for (const id of ["metric-customers", "metric-high", "metric-tickets", "metric-approvals"]) $(`#${id}`).textContent = "—";
  $("#approval-nav-count").textContent = "0";
  $("#agent-detail").hidden = true;
  $("#notice").hidden = true;
  $("#agent-task-form").reset();
  $("#proposal-form").reset();
  $("#customer-search").value = "";
  $("#proposal-dialog").close();
  updateAgentGoalFields(false);
}

function showLogin(message = "Sign in to continue.", isError = false) {
  clearWorkspace();
  session.authenticated = false;
  session.user = null;
  session.csrf = null;
  session.workspaceId = null;
  session.role = null;
  session.workspaces = [];
  $("#workspace-select").replaceChildren();
  $("#session-display-name").textContent = "";
  $("#session-username").textContent = "";
  $("#workspace-role").textContent = "";
  $("#workspace-shell").hidden = true;
  $("#auth-panel").hidden = false;
  $("#login-password").value = "";
  $("#login-submit").disabled = false;
  $("#auth-message").textContent = message;
  $("#auth-message").classList.toggle("error", isError);
}

function applyPermissions() {
  document.querySelectorAll("[data-permission]").forEach((node) => {
    node.hidden = !can(node.dataset.permission) || (node.dataset.permission === "members.manage" && session.mode === "demo");
  });
  $("#agent-task-form").querySelectorAll("input, select, textarea, button").forEach((node) => {
    node.disabled = !can("agent.submit");
  });
  $("#agent-access-note").hidden = can("agent.submit");
  $("#submit-proposal").disabled = !can("proposal.create");
  updateAgentGoalFields(false);
}

async function selectWorkspace(workspaceId) {
  clearWorkspace();
  const workspace = session.workspaces.find((item) => item.id === workspaceId);
  session.workspaceId = workspace?.id || null;
  session.role = workspace?.role || null;
  $("#workspace-select").value = workspace?.id || "";
  $("#workspace-role").textContent = workspace?.role || "No access";
  $("#workspace-empty").hidden = Boolean(workspace);
  $("#workspace-content").hidden = !workspace;
  $("#refresh-button").disabled = !workspace;
  applyPermissions();
  if (!workspace) return;
  if (state.view === "workspace" && !can("members.manage")) setView("overview");
  await refreshAll();
}

async function acceptSession(data) {
  if (!data.authenticated || !data.user || !Array.isArray(data.workspaces)) {
    throw new Error("The session response could not be verified.");
  }
  const previous = session.workspaceId;
  session.authenticated = true;
  session.mode = data.mode;
  session.user = data.user;
  session.csrf = data.csrf_token;
  session.workspaces = data.workspaces;
  $("#session-display-name").textContent = data.user.display_name;
  $("#session-username").textContent = data.user.username;
  $("#environment-name").textContent = data.mode === "demo" ? "Demo environment" : "Signed-in workspace";
  $("#logout-button").hidden = data.mode === "demo";
  $("#workspace-select").innerHTML = data.workspaces.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join("");
  $("#auth-panel").hidden = true;
  $("#workspace-shell").hidden = false;
  const selected = data.workspaces.find((item) => item.id === previous) || data.workspaces[0];
  await selectWorkspace(selected?.id);
}

async function bootstrapSession() {
  try {
    // The read-only demo browser cannot visit authentication endpoints. This
    // server-rendered opt-in avoids that request; failures never enable demo.
    if (document.documentElement.dataset.authMode === "demo") {
      await acceptSession({
        mode: "demo", authenticated: true,
        user: { id: "demo-user", username: "demo", display_name: "Demo Operator" },
        csrf_token: null,
        workspaces: [{ id: "demo", name: "Demo workspace", role: "admin" }]
      });
      return;
    }
    const data = await api("/api/auth/session", {}, { unscoped: true });
    await acceptSession(data);
  } catch (error) {
    if (error.name === "AbortError") return;
    showLogin(error.status === 401 ? "Sign in to continue." : "Your session could not be checked. Please sign in again.", error.status !== 401);
  }
}

async function signIn(event) {
  event.preventDefault();
  $("#login-submit").disabled = true;
  $("#auth-message").textContent = "Signing in…";
  $("#auth-message").classList.remove("error");
  const body = JSON.stringify({ username: $("#login-username").value.trim(), password: $("#login-password").value });
  $("#login-password").value = "";
  try {
    const data = await api("/api/auth/login", { method: "POST", body }, { unscoped: true });
    await acceptSession(data);
  } catch (error) {
    if (error.name !== "AbortError") showLogin(error.message, true);
  } finally {
    $("#login-submit").disabled = false;
  }
}

async function signOut() {
  $("#logout-button").disabled = true;
  try {
    await api("/api/auth/logout", { method: "POST" }, { unscoped: true });
    showLogin("You have signed out.");
  } catch (error) {
    if (error.name !== "AbortError") showLogin("Sign-out could not be confirmed. Sign in to retry.", true);
  } finally {
    $("#logout-button").disabled = false;
  }
}

const dateLabel = (value) => {
  if (!value) return "—";
  return new Date(`${value}T00:00:00`).toLocaleDateString(undefined, {
    year: "numeric", month: "short", day: "numeric"
  });
};

const badge = (value) => {
  const safe = escapeHtml(value);
  return `<span class="badge badge-${safe}">${safe}</span>`;
};

function notice(message, isError = false) {
  const node = $("#notice");
  node.textContent = message;
  node.classList.toggle("error", isError);
  node.hidden = false;
  window.clearTimeout(notice.timer);
  notice.timer = window.setTimeout(() => { node.hidden = true; }, 5000);
}

function setView(view) {
  if (!session.authenticated || (view === "workspace" && !can("members.manage"))) return;
  state.view = view;
  document.querySelectorAll(".view").forEach((node) => {
    node.classList.toggle("active", node.id === `view-${view}`);
  });
  document.querySelectorAll("[data-view]").forEach((node) => {
    node.classList.toggle("active", node.classList.contains("nav-item") && node.dataset.view === view);
  });
  const headings = {
    overview: ["Operations overview", "Review customer health, support activity, and proposed follow-ups."],
    customers: ["Customer directory", "Search and filter the deterministic CRM dataset."],
    tickets: ["Support tickets", "Review customer-linked issues and their current status."],
    "agent-runs": ["Agent tasks", "Track customer queries, review results, and manage running tasks."],
    approvals: ["Approval queue", "Review each proposed write before it changes CRM data."],
    followups: ["Follow-up tasks", "Only approved proposals appear here."],
    workspace: ["Workspace access", "Manage member roles and review workspace activity."]
  };
  $("#page-title").textContent = headings[view][0];
  $("#page-description").textContent = headings[view][1];
  if (view === "customers") loadCustomers("customer").catch(reportError);
  if (view === "tickets") loadTickets().catch(reportError);
  window.clearTimeout(agentView.timer);
  if (view === "agent-runs") loadAgentRuns().catch(reportError);
  if (view === "approvals") loadApprovals().catch(reportError);
  if (view === "followups") loadFollowups().catch(reportError);
  if (view === "workspace") loadWorkspaceAccess().catch(reportError);
}

async function loadSummary() {
  const data = await api("/api/summary");
  $("#metric-customers").textContent = data.customers;
  $("#metric-high").textContent = data.high_priority_customers;
  $("#metric-tickets").textContent = data.open_tickets;
  $("#metric-approvals").textContent = data.pending_approvals;
  $("#approval-nav-count").textContent = data.pending_approvals;
}

async function loadCustomers(target = "overview") {
  const prefix = target === "overview" ? "overview" : "customer";
  const priority = $(`#${prefix}-priority`).value;
  const inactiveDays = $(`#${prefix}-inactive`).value;
  const params = new URLSearchParams();
  if (priority) params.set("priority", priority);
  if (inactiveDays) params.set("inactive_days", inactiveDays);
  const [customerData, ticketData] = await Promise.all([
    api(`/crm/customers?${params}`),
    api("/tickets?status=open")
  ]);
  state.customers = customerData.items;
  state.tickets = ticketData.items;
  const ticketCounts = new Map();
  state.tickets.forEach((ticket) => {
    ticketCounts.set(ticket.customer_id, (ticketCounts.get(ticket.customer_id) || 0) + 1);
  });
  if (target === "overview") {
    $("#overview-customer-rows").innerHTML = state.customers.slice(0, 8).map((customer) => `
      <tr>
        <td><span class="customer-name">${escapeHtml(customer.name)}</span><span class="subtext">${escapeHtml(customer.id)}</span></td>
        <td>${badge(customer.priority)}</td>
        <td>${dateLabel(customer.last_contact)}</td>
        <td>${escapeHtml(customer.owner)}</td>
        <td>${ticketCounts.get(customer.id) || 0}</td>
        <td><button class="small-action" data-propose="${escapeHtml(customer.id)}" ${can("proposal.create") ? "" : "disabled"}>Propose follow-up</button></td>
      </tr>`).join("") || '<tr><td colspan="6" class="empty">No customers match these filters.</td></tr>';
  } else {
    const search = ($("#customer-search").value || "").toLowerCase();
    const rows = state.customers.filter((customer) =>
      customer.name.toLowerCase().includes(search) || customer.id.toLowerCase().includes(search)
    );
    $("#customer-rows").innerHTML = rows.map((customer) => `
      <tr>
        <td><span class="customer-name">${escapeHtml(customer.name)}</span><span class="subtext">${escapeHtml(customer.id)}</span></td>
        <td>${escapeHtml(customer.email)}</td>
        <td>${badge(customer.priority)}</td>
        <td>${badge(customer.status)}</td>
        <td>${dateLabel(customer.last_contact)}</td>
        <td>${escapeHtml(customer.owner)}</td>
        <td><button class="small-action" data-propose="${escapeHtml(customer.id)}" ${can("proposal.create") ? "" : "disabled"}>Propose</button></td>
      </tr>`).join("") || '<tr><td colspan="7" class="empty">No customers match these filters.</td></tr>';
  }
}

async function loadTickets() {
  const status = $("#ticket-status").value;
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  const data = await api(`/tickets?${params}`);
  state.tickets = data.items;
  $("#ticket-rows").innerHTML = data.items.map((ticket) => `
    <tr>
      <td><span class="customer-name">${escapeHtml(ticket.id)}</span></td>
      <td>${escapeHtml(ticket.customer_id)}</td>
      <td>${escapeHtml(ticket.title)}</td>
      <td>${badge(ticket.priority)}</td>
      <td>${badge(ticket.status)}</td>
      <td>${dateLabel(ticket.created_at)}</td>
    </tr>`).join("") || '<tr><td colspan="6" class="empty">No tickets found.</td></tr>';
}

function approvalCard(approval, compact = false) {
  const buttons = approval.status === "pending" && can("approval.decide") ? `
    <div class="approval-actions">
      <button class="button button-quiet" data-decision="reject" data-id="${escapeHtml(approval.id)}">Reject</button>
      <button class="button button-primary" data-decision="approve" data-id="${escapeHtml(approval.id)}">Approve & create</button>
    </div>` : "";
  if (compact) return `
    <div class="compact-item">
      <div><strong>${escapeHtml(approval.title)}</strong><small>${escapeHtml(approval.customer_id)} · ${escapeHtml(approval.created_by)}</small></div>
      ${badge(approval.status)}
    </div>`;
  return `
    <article class="approval-card">
      <div class="approval-card-header"><div><h3>${escapeHtml(approval.title)}</h3><span class="approval-meta">${escapeHtml(approval.id)} · ${escapeHtml(approval.customer_id)} · Created by ${escapeHtml(approval.created_by)}</span></div>${badge(approval.status)}</div>
      <p>${escapeHtml(approval.reason)}</p>
      <div class="approval-meta">Idempotency key: ${escapeHtml(approval.idempotency_key)}</div>
      ${buttons}
    </article>`;
}

async function loadApprovals() {
  const data = await api("/approvals");
  state.approvals = data.items;
  $("#approval-list").innerHTML = data.items.map((item) => approvalCard(item)).join("") ||
    '<div class="panel empty">No approval requests yet. Create a proposal from the customer directory.</div>';
  $("#overview-approvals").innerHTML = data.items.filter((item) => item.status === "pending").slice(0, 3).map((item) => approvalCard(item, true)).join("") ||
    '<div class="empty">No pending approvals.</div>';
  await loadSummary();
}

async function loadFollowups() {
  const data = await api("/followups");
  state.followups = data.items;
  $("#followup-rows").innerHTML = data.items.map((item) => `
    <tr><td><span class="customer-name">${escapeHtml(item.id)}</span></td><td>${escapeHtml(item.customer_id)}</td><td>${escapeHtml(item.title)}</td><td>${badge(item.status)}</td><td>${escapeHtml(item.approval_id)}</td><td>${escapeHtml(item.created_at)}</td></tr>`).join("") ||
    '<tr><td colspan="6" class="empty">No follow-ups have been created.</td></tr>';
  $("#overview-followups").innerHTML = data.items.slice(0, 3).map((item) => `
    <div class="compact-item"><div><strong>${escapeHtml(item.title)}</strong><small>${escapeHtml(item.customer_id)} · ${escapeHtml(item.id)}</small></div>${badge(item.status)}</div>`).join("") ||
    '<div class="empty">No verified follow-ups yet.</div>';
  await loadSummary();
}

const runStatusLabel = (run) => {
  if (run.status === "running" && run.cancel_requested_at != null) return "Cancelling";
  return ({
    queued: "Queued", running: "Running", verified: "Verified",
    completed_unverified: "Unverified", failed: "Failed", cancelled: "Cancelled"
  })[run.status] || run.status;
};

const runTimeLabel = (value) => {
  if (value == null) return "—";
  const date = typeof value === "number" ? new Date(value * 1000)
    : new Date(value.includes("T") ? value : `${value.replace(" ", "T")}Z`);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
};

function agentStatusBadge(run) {
  return `<span class="badge badge-run-${escapeHtml(run.status)}" data-run-status="${escapeHtml(run.status)}">${escapeHtml(runStatusLabel(run))}</span>`;
}

function agentCancelButton(run) {
  if (!can("agent.cancel") || !["queued", "running"].includes(run.status)) return "";
  const pending = run.cancel_requested_at != null || agentView.cancelling.has(run.id);
  return `<button class="button button-quiet agent-cancel" data-cancel-run="${escapeHtml(run.id)}" ${pending ? "disabled" : ""}>${pending ? "Cancellation requested" : "Cancel task"}</button>`;
}

function renderAgentRuns(runs) {
  const html = runs.map((run) => {
    const result = run.result;
    const rows = result?.answer?.rows;
    const summary = result
      ? `${Array.isArray(rows) ? rows.length : 0} result rows · ${result.elapsed_seconds ?? "—"}s`
      : run.error_code || (run.status === "queued" ? "Waiting to start"
        : run.status === "cancelled" ? "Task cancelled" : run.cancel_requested_at != null
          ? "Stopping the current attempt" : "Task in progress");
    return `
      <article class="agent-run-card" data-run-id="${escapeHtml(run.id)}">
        <div class="agent-run-header">
          <div><strong>${escapeHtml(run.task_id)}</strong><small>${escapeHtml(run.id)}</small></div>
          ${agentStatusBadge(run)}
        </div>
        <small>${run.provider === "fixture" ? "Sample run" : "Configured model"} · ${escapeHtml(runTimeLabel(run.created_at))}</small>
        <div class="agent-run-result">${escapeHtml(summary)}</div>
        <div class="agent-run-actions">
          <span class="agent-attempts">Attempts: ${escapeHtml(run.attempt_count)} / ${escapeHtml(run.max_attempts)}</span>
          <button class="text-button" data-run-detail="${escapeHtml(run.id)}">View results</button>
          ${agentCancelButton(run)}
        </div>
      </article>`;
  }).join("") || '<div class="empty">No tasks yet. Submit a customer query to begin.</div>';
  // Leave unchanged cards in place so periodic refresh does not steal button focus.
  if (agentView.listHtml !== html) {
    $("#agent-run-list").innerHTML = html;
    agentView.listHtml = html;
  }
}

function scheduleAgentRefresh() {
  window.clearTimeout(agentView.timer);
  if (!session.authenticated || !session.workspaceId || state.view !== "agent-runs" || document.hidden) return;
  agentView.timer = window.setTimeout(() => {
    loadAgentRuns().catch(reportError);
  }, 2000);
}

function loadAgentRuns() {
  if (!session.authenticated || !session.workspaceId) return Promise.resolve();
  if (agentView.refresh) return agentView.refresh;
  const generation = session.generation;
  const refresh = (async () => {
    const data = await api("/api/agent/runs?limit=30");
    if (state.view !== "agent-runs") return;
    renderAgentRuns(data.items);
    const modelOption = $('#agent-provider option[value="compatible"]');
    modelOption.disabled = !(data.allowed_providers || []).includes("compatible");
    if (modelOption.disabled && $("#agent-provider").value === "compatible") {
      $("#agent-provider").value = "fixture";
    }
    $("#agent-provider-note").textContent = modelOption.disabled
      ? "Sample runs have no model charges. Model access is not enabled for this workspace."
      : "Sample runs have no model charges. The configured model can incur charges.";
    if (agentView.detailId) await loadAgentDetail(agentView.detailId);
  })().finally(() => {
    if (currentScope(generation) && agentView.refresh === refresh) {
      agentView.refresh = null;
      scheduleAgentRefresh();
    }
  });
  agentView.refresh = refresh;
  return agentView.refresh;
}

const eventLabel = (kind) => ({
  queued: "Task queued", enqueued: "Task queued", claimed: "Attempt started",
  cancel_requested: "Cancellation requested", cancelled: "Task cancelled",
  lease_expired: "Attempt stopped responding", retry_queued: "Recovery queued",
  requeued: "Recovery queued", migrated: "Previous task restored", recovered: "Task recovered", verified: "Result verified", completed_unverified: "Completed without verification",
  failed: "Task failed", legacy_worker_interrupted: "Previous worker interrupted"
})[kind] || kind.replaceAll("_", " ");

function renderAgentDetail(run, events) {
  const rows = run.result?.answer?.rows;
  const columns = Array.isArray(rows) && rows.length ? Object.keys(rows[0]) : [];
  const resultTable = columns.length ? `
    <div class="table-wrap"><table class="agent-result-table"><thead><tr>${columns.map((key) => `<th>${escapeHtml(key.replaceAll("_", " "))}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr>${columns.map((key) => `<td>${escapeHtml(row[key])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
    : `<p class="empty">${Array.isArray(rows) ? "The query returned no matching records." : run.status === "cancelled" ? "No completed result: this task was cancelled." : run.status === "failed" ? "No completed result is available." : "Results will appear when the task completes."}</p>`;
  const html = `
    <div class="agent-detail-summary">
      <div><h3>${escapeHtml(run.task_id)}</h3><small>${escapeHtml(run.id)}</small></div>
      ${agentStatusBadge(run)}${agentCancelButton(run)}
    </div>
    <p class="agent-instruction-copy">${escapeHtml(run.task.instruction)}</p>
    <dl class="agent-detail-metrics">
      <div><dt>Attempts</dt><dd>${escapeHtml(run.attempt_count)} / ${escapeHtml(run.max_attempts)}</dd></div>
      <div><dt>Started</dt><dd>${escapeHtml(runTimeLabel(run.started_at))}</dd></div>
      <div><dt>Last heartbeat</dt><dd>${escapeHtml(runTimeLabel(run.last_heartbeat_at))}</dd></div>
      <div><dt>Finished</dt><dd>${escapeHtml(runTimeLabel(run.finished_at))}</dd></div>
    </dl>
    ${run.error_code ? `<p class="agent-error">${escapeHtml(run.error_code)}</p>` : ""}
    ${run.result?.grade ? `<p class="agent-grade">Independent verification: <strong>${run.result.grade.passed ? "Passed" : "Failed"}</strong>${run.result.grade.codes?.length ? ` · ${escapeHtml(run.result.grade.codes.join(", "))}` : ""}</p>` : ""}
    <h3 class="agent-detail-heading">Query results</h3>${resultTable}
    <h3 class="agent-detail-heading">Activity</h3>
    <ol class="agent-timeline">${events.map((event) => `<li><div><strong>${escapeHtml(eventLabel(event.kind))}</strong><span>${event.attempt_count ? `Attempt ${escapeHtml(event.attempt_count)} · ` : ""}${escapeHtml(runTimeLabel(event.created_at))}</span>${event.code ? `<small>${escapeHtml(event.code)}</small>` : ""}</div></li>`).join("") || '<li>No recorded activity.</li>'}</ol>`;
  const content = $("#agent-detail-content");
  if (agentView.detailHtml !== html) {
    content.innerHTML = html;
    agentView.detailHtml = html;
  }
}

async function loadAgentDetail(runId) {
  const version = ++agentView.detailVersion;
  const [record, events] = await Promise.all([
    api(`/api/agent/runs/${encodeURIComponent(runId)}`),
    api(`/api/agent/runs/${encodeURIComponent(runId)}/events`)
  ]);
  if (version !== agentView.detailVersion || agentView.detailId !== runId || state.view !== "agent-runs") return;
  renderAgentDetail(record.run, events.items);
}

async function openAgentDetail(runId) {
  const generation = session.generation;
  agentView.detailId = runId;
  agentView.detailHtml = null;
  $("#agent-detail").hidden = false;
  $("#agent-detail-content").innerHTML = '<p class="empty">Loading results…</p>';
  try {
    await loadAgentDetail(runId);
    if (agentView.detailId === runId) $("#agent-detail").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    if (currentScope(generation) && error.name !== "AbortError" && agentView.detailId === runId) $("#agent-detail-content").textContent = error.message;
  }
}

async function cancelAgentTask(runId) {
  if (!can("agent.cancel") || agentView.cancelling.has(runId)) return;
  const generation = session.generation;
  agentView.cancelling.add(runId);
  document.querySelectorAll(`[data-cancel-run="${CSS.escape(runId)}"]`).forEach((button) => { button.disabled = true; });
  try {
    // Drain a previous read before mutating so it cannot repaint pre-cancel state.
    if (agentView.refresh) await agentView.refresh.catch(() => {});
    if (!currentScope(generation)) return;
    const response = await api(`/api/agent/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
    notice(response.run.status === "cancelled" ? "Task cancelled."
      : response.run.cancel_requested_at != null ? "Cancellation requested. The current attempt is stopping."
        : `Task already ${runStatusLabel(response.run).toLowerCase()}.`);
  } catch (error) {
    reportError(error);
  } finally {
    if (currentScope(generation)) {
      agentView.cancelling.delete(runId);
      agentView.listHtml = null;
      agentView.detailHtml = null;
      await loadAgentRuns().catch(reportError);
    }
  }
}

function updateAgentGoalFields(resetInstruction = true) {
  const kind = $("#agent-task-kind").value;
  for (const [id, targetKind] of [["agent-segment-fields", "customer_segment"], ["agent-customer-fields", "customer_lookup"], ["agent-ticket-fields", "ticket_lookup"]]) {
    const group = $(`#${id}`);
    group.hidden = kind !== targetKind;
    group.querySelectorAll("input, select").forEach((input) => { input.disabled = group.hidden || !can("agent.submit"); });
  }
  updateAgentInstruction(resetInstruction);
}

function updateAgentInstruction(force = false) {
  const kind = $("#agent-task-kind").value;
  let instruction;
  if (kind === "customer_segment") {
    const priority = $("#agent-priority").value;
    const days = $("#agent-inactive-days").value;
    instruction = `Find every ${priority ? `${priority}-priority ` : ""}customer${days !== "" ? ` who has not been contacted for at least ${days} days` : ""}. Return complete customer records and the dataset date.`;
  } else if (kind === "customer_lookup") {
    instruction = `Find customer ${$("#agent-customer-id").value.trim()} and return its complete customer record.`;
  } else {
    const customer = $("#agent-ticket-customer-id").value.trim();
    const status = $("#agent-ticket-status").value;
    instruction = `Find all ${status ? `${status} ` : ""}support tickets${customer ? ` for customer ${customer}` : ""} and return complete ticket records.`;
  }
  const field = $("#agent-instruction");
  if (force || field.value === agentView.defaultInstruction) field.value = instruction;
  agentView.defaultInstruction = instruction;
}

async function submitAgentTask(event) {
  event.preventDefault();
  if (!can("agent.submit")) return;
  const generation = session.generation;
  const kind = $("#agent-task-kind").value;
  let goal;
  if (kind === "customer_segment") {
    const days = $("#agent-inactive-days").value;
    goal = { kind, priority: $("#agent-priority").value || null, inactive_days: days === "" ? null : Number(days) };
  } else if (kind === "customer_lookup") {
    goal = { kind, customer_id: $("#agent-customer-id").value.trim() };
  } else {
    goal = { kind, customer_id: $("#agent-ticket-customer-id").value.trim() || null, status: $("#agent-ticket-status").value || null };
  }
  const body = JSON.stringify({
    provider: $("#agent-provider").value,
    task: { task_id: $("#agent-task-id").value.trim(), instruction: $("#agent-instruction").value.trim(), goal }
  });
  if (!agentView.submission || agentView.submission.body !== body) {
    agentView.submission = { body, key: `ui-${crypto.randomUUID()}` };
  }
  const button = $("#agent-submit");
  button.disabled = true;
  try {
    const response = await api("/api/agent/runs", {
      method: "POST", headers: { "Idempotency-Key": agentView.submission.key }, body: agentView.submission.body
    });
    // Acknowledged submissions may be repeated intentionally; uncertain failures
    // retain the same body/key so Retry cannot enqueue a second logical request.
    agentView.submission = null;
    notice(response.created ? `Task queued: ${response.run.id}.` : `Task already queued: ${response.run.id}.`);
    if (agentView.refresh) await agentView.refresh.catch(() => {});
    if (!currentScope(generation)) return;
    await loadAgentRuns();
  } catch (error) {
    reportError(error);
  } finally {
    if (currentScope(generation)) button.disabled = !can("agent.submit");
  }
}

function openProposal(customerId) {
  if (!can("proposal.create")) return;
  const customer = state.customers.find((item) => item.id === customerId);
  if (!customer) return;
  $("#proposal-customer-id").value = customer.id;
  $("#proposal-customer-name").value = `${customer.name} (${customer.id})`;
  $("#proposal-title").value = "Schedule customer follow-up";
  $("#proposal-reason").value = `Customer priority is ${customer.priority}. Last contact was ${customer.last_contact}. Review open support tickets before the call.`;
  $("#proposal-dialog").showModal();
}

async function submitProposal(event) {
  event.preventDefault();
  if (!can("proposal.create")) return;
  const generation = session.generation;
  const customerId = $("#proposal-customer-id").value;
  const button = $("#submit-proposal");
  button.disabled = true;
  try {
    const result = await api("/approvals", {
      method: "POST",
      headers: { "Idempotency-Key": `ui-${crypto.randomUUID()}` },
      body: JSON.stringify({
        customer_id: customerId,
        title: $("#proposal-title").value,
        reason: $("#proposal-reason").value,
        ...(session.mode === "demo" ? { created_by: "Demo Operator" } : {})
      })
    });
    $("#proposal-dialog").close();
    notice(result.created ? "Proposal submitted. No CRM record has been changed." : "Existing proposal returned.");
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    reportError(error);
  } finally {
    if (currentScope(generation)) button.disabled = !can("proposal.create");
  }
}

async function decideApproval(action, approvalId) {
  if (!can("approval.decide")) return;
  const endpoint = `/approvals/${encodeURIComponent(approvalId)}/${action}`;
  try {
    const result = await api(endpoint, {
      method: "POST",
      body: JSON.stringify(session.mode === "demo" ? { approver: "Demo Operator" } : {})
    });
    if (action === "approve") {
      notice(result.verified
        ? `Approved. Follow-up ${result.followup.id} was independently verified.`
        : "Approved, but verification failed. Check the operation record.");
    } else {
      notice("Proposal rejected. No follow-up was created.");
    }
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    reportError(error);
  }
}

async function refreshAll() {
  if (!session.authenticated || !session.workspaceId) return;
  try {
    await Promise.all([loadSummary(), loadCustomers("overview"), loadApprovals(), loadFollowups()]);
    if (state.view === "tickets") await loadTickets();
    if (state.view === "customers") await loadCustomers("customer");
    if (state.view === "agent-runs") await loadAgentRuns();
    if (state.view === "workspace") await loadWorkspaceAccess();
  } catch (error) {
    reportError(error);
  }
}

async function loadWorkspaceAccess() {
  if (!can("members.manage") || session.mode === "demo") return;
  const [members, audit] = await Promise.all([
    api("/api/workspace/members"), api("/api/workspace/audit?limit=50")
  ]);
  $("#member-rows").innerHTML = members.items.map((member) => `
    <tr>
      <td><span class="customer-name">${escapeHtml(member.display_name)}</span><span class="subtext">${escapeHtml(member.username)} · ${escapeHtml(member.id)}</span></td>
      <td><select aria-label="Role for ${escapeHtml(member.username)}" data-member-role="${escapeHtml(member.id)}">${["viewer", "operator", "approver", "admin"].map((role) => `<option value="${role}" ${member.role === role ? "selected" : ""}>${role}</option>`).join("")}</select></td>
      <td><div class="member-actions"><button class="button button-secondary" data-member-save="${escapeHtml(member.id)}">Save role</button><button class="button button-quiet" data-member-remove="${escapeHtml(member.id)}">Remove access</button></div></td>
    </tr>`).join("");
  $("#audit-rows").innerHTML = audit.items.map((event) => `
    <tr><td>${escapeHtml(runTimeLabel(event.created_at))}</td><td>${escapeHtml(event.action)}</td><td>${escapeHtml(event.user_id || "—")}</td><td>${escapeHtml(event.outcome)}</td><td>${escapeHtml(event.target || "—")}</td></tr>`).join("") || '<tr><td colspan="5" class="empty">No recorded activity.</td></tr>';
}

async function updateMember(userId, remove = false) {
  if (!can("members.manage")) return;
  const generation = session.generation;
  const role = document.querySelector(`[data-member-role="${CSS.escape(userId)}"]`).value;
  try {
    await api(`/api/workspace/members/${encodeURIComponent(userId)}`, {
      method: remove ? "DELETE" : "PUT", ...(remove ? {} : { body: JSON.stringify({ role }) })
    });
    if (!currentScope(generation)) return;
    if (session.user.id === userId) await bootstrapSession();
    else await loadWorkspaceAccess();
    notice(remove ? "Workspace access removed." : "Workspace role updated.");
  } catch (error) {
    reportError(error);
  }
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-view], [data-propose], [data-decision], [data-run-detail], [data-cancel-run], [data-close-proposal], [data-member-save], [data-member-remove]");
  if (!target || target.disabled) return;
  if (target.hasAttribute("data-close-proposal")) $("#proposal-dialog").close();
  if (target.dataset.view) setView(target.dataset.view);
  if (target.dataset.propose) openProposal(target.dataset.propose);
  if (target.dataset.decision) decideApproval(target.dataset.decision, target.dataset.id);
  if (target.dataset.runDetail) openAgentDetail(target.dataset.runDetail);
  if (target.dataset.cancelRun) cancelAgentTask(target.dataset.cancelRun);
  if (target.dataset.memberSave) updateMember(target.dataset.memberSave);
  if (target.dataset.memberRemove) updateMember(target.dataset.memberRemove, true);
});
$("#proposal-form").addEventListener("submit", submitProposal);
$("#agent-task-form").addEventListener("submit", submitAgentTask);
$("#agent-task-kind").addEventListener("change", () => updateAgentGoalFields());
document.querySelectorAll(".agent-fields input, .agent-fields select").forEach((input) => {
  input.addEventListener("input", () => updateAgentInstruction());
});
$("#close-agent-detail").addEventListener("click", () => {
  agentView.detailId = null;
  agentView.detailVersion += 1;
  $("#agent-detail").hidden = true;
});
document.addEventListener("visibilitychange", () => {
  window.clearTimeout(agentView.timer);
  if (!document.hidden && state.view === "agent-runs") loadAgentRuns().catch(reportError);
});
$("#refresh-agent-runs").addEventListener("click", () => loadAgentRuns().catch(reportError));
$("#refresh-button").addEventListener("click", refreshAll);
$("#overview-priority").addEventListener("change", () => loadCustomers("overview").catch(reportError));
$("#overview-inactive").addEventListener("change", () => loadCustomers("overview").catch(reportError));
$("#customer-priority").addEventListener("change", () => loadCustomers("customer").catch(reportError));
$("#customer-inactive").addEventListener("change", () => loadCustomers("customer").catch(reportError));
$("#customer-search").addEventListener("input", () => loadCustomers("customer").catch(reportError));
$("#ticket-status").addEventListener("change", () => loadTickets().catch(reportError));
$("#login-form").addEventListener("submit", signIn);
$("#logout-button").addEventListener("click", signOut);
$("#workspace-select").addEventListener("change", (event) => selectWorkspace(event.target.value));

updateAgentGoalFields(false);
bootstrapSession();
