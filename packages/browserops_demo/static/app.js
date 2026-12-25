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
  operator: ["read", "agent.submit", "agent.cancel", "proposal.create", "operation.execute", "evidence.read"],
  approver: ["read", "approval.decide", "evidence.read"],
  admin: ["read", "agent.submit", "agent.cancel", "proposal.create", "approval.decide", "operation.execute", "members.manage", "audit.read", "evidence.read", "evidence.manage"]
};
const can = (permission) => session.authenticated && (rolePermissions[session.role] || []).includes(permission);
const staleRequest = () => new DOMException("Workspace request was superseded", "AbortError");
const currentScope = (generation) => generation === session.generation && session.authenticated;
const operationView = { busy: new Set(), uncertain: new Map(), proposal: null };
const agentView = {
  refresh: null, timer: null, detailId: null, detailVersion: 0,
  submission: null, cancelling: new Set(), listHtml: null, detailHtml: null, defaultInstruction: null
};
const evidenceView = { retentionDirty: false, accessVersion: 0, downloading: new Set(), prunePreview: null, auditCursor: 0, auditThrough: null, busy: false };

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
  if (typeof marketView !== "undefined") marketView?.reset();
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
  evidenceView.downloading.clear();
  evidenceView.prunePreview = null;
  evidenceView.auditCursor = 0;
  evidenceView.auditThrough = null;
  evidenceView.busy = false;
  $("#evidence-controls").querySelectorAll("button").forEach((button) => { button.disabled = false; });
  $("#evidence-prune-result").textContent = "";
  $("#evidence-prune-confirm").hidden = true;
  evidenceView.retentionDirty = false;
  evidenceView.accessVersion += 1;
  $("#evidence-retention-days").value = "";
  $("#evidence-policy-summary").textContent = "";
  $("#evidence-audit-note").textContent = "Each export contains up to 1,000 events, in order.";
  operationView.busy.clear();
  operationView.uncertain.clear();
  operationView.proposal = null;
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
  clearIntent();
  $("#intent-form").hidden = true;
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
  if (typeof marketView !== "undefined") marketView?.show(can("agent.submit"));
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
  $("#proposal-intro").textContent = data.mode === "demo"
    ? "This creates an approval request only. Approval creates its follow-up in this demo."
    : "Submit an exact follow-up for review. Approval and execution are separate; an authorized operator must execute the approved request.";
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
    approvals: ["Approval queue", "Review exact proposals, approve them, and confirm authorized execution."],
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

const operationLabels = {
  pending_approval: "Awaiting approval", ready: "Ready to execute", rejected: "Rejected",
  revoked: "Revoked", committed: "Saved · confirmation pending", verified: "Verified",
  verification_failed: "Saved · verification failed"
};
const operationMessages = {
  pending_approval: "Review this exact follow-up and customer snapshot. Approval does not write to CRM.",
  ready: "Approved. An authorized operator can execute this saved request.",
  rejected: "This proposal was rejected. No follow-up was created.",
  revoked: "Approval was revoked before execution. No follow-up was created.",
  committed: "The write was saved. Confirm the persisted result before considering it complete.",
  verified: "The saved follow-up matches the approved request.",
  verification_failed: "A saved write exists, but verification did not pass. Recheck the record; this request cannot create another follow-up."
};
const operationExpired = (operation) => operation && ["pending_approval", "ready"].includes(operation.status) && Number(operation.expires_at) * 1000 <= Date.now();
const operationErrorMessage = (error) => ({
  operation_expired: "This approval has expired. Submit a new proposal.",
  approval_expired: "This approval has expired. Submit a new proposal.",
  authority_revoked: "The authority for this request has changed. Submit a new proposal for review.",
  authorization_revoked: "The authority for this request has changed. Submit a new proposal for review.",
  source_changed: "The customer record changed after this proposal. Submit a new proposal with the current customer details.",
  customer_changed: "The customer record changed after this proposal. Submit a new proposal with the current customer details.",
  payload_mismatch: "The reviewed version no longer matches this request. Refresh before continuing.",
  operation_unbound: "This historical request must be submitted again before it can be executed.",
  operation_not_ready: "This request is no longer ready for execution. Refresh its saved state.",
  operation_already_committed: "This request already has a saved write. Check the saved result.",
  verification_unavailable: "The write is saved, but its result could not be checked. Recheck the saved result.",
  verification_mismatch: "The saved record differs from the approved request. Recheck the record before taking further action."
})[error.message] || error.message;

function approvalCard(approval, compact = false) {
  const operation = approval.operation;
  const secure = session.mode === "secure";
  const expired = operationExpired(operation);
  const label = secure
    ? (operation ? (expired ? "Expired · resubmit" : operationLabels[operation.status] || operation.status) : "Historical record")
    : approval.status;
  const stateBadge = secure
    ? `<span class="badge badge-operation-${escapeHtml(expired ? "expired" : operation?.status || "legacy")}" data-operation-status>${escapeHtml(label)}</span>`
    : badge(approval.status);
  if (compact) return `
    <div class="compact-item">
      <div><strong>${escapeHtml(approval.title)}</strong><small>${escapeHtml(approval.customer_id)} · ${escapeHtml(approval.created_by)}</small></div>
      ${stateBadge}
    </div>`;
  const busy = operation && operationView.busy.has(operation.id);
  const uncertain = operation && operationView.uncertain.has(operation.id);
  const disabled = busy ? "disabled" : "";
  let buttons = "";
  if (approval.status === "pending" && can("approval.decide") && (!secure || (operation && !expired))) {
    buttons += `<button class="button button-quiet" data-decision="reject" data-id="${escapeHtml(approval.id)}" ${disabled}>Reject</button>
      <button class="button button-primary" data-decision="approve" data-id="${escapeHtml(approval.id)}" ${disabled}>${secure ? "Approve request" : "Approve & create"}</button>`;
  }
  if (secure && operation) {
    const operationId = escapeHtml(operation.id);
    if (uncertain && can("operation.execute")) {
      buttons += `<button class="button button-primary" data-operation-action="recover" data-operation-id="${operationId}" ${disabled}>Check saved result</button>`;
    } else if (operation.status === "ready" && !expired && can("operation.execute")) {
      buttons += `<button class="button button-primary" data-operation-action="execute" data-operation-id="${operationId}" ${disabled}>Execute approved follow-up</button>`;
    } else if (["committed", "verification_failed"].includes(operation.status) && can("operation.execute")) {
      buttons += `<button class="button button-primary" data-operation-action="verify" data-operation-id="${operationId}" ${disabled}>Recheck saved result</button>`;
    }
    if (operation.status === "ready" && can("approval.decide")) {
      buttons += `<button class="button button-quiet" data-operation-action="revoke" data-operation-id="${operationId}" ${disabled}>Revoke approval</button>`;
    }
  }
  let review = "";
  if (secure && operation) {
    const payload = operation.payload;
    const customer = payload.customer_snapshot;
    review = `
      <dl class="operation-facts">
        <div><dt>Customer at submission</dt><dd>${escapeHtml(customer.name)} · ${escapeHtml(customer.id)}</dd></div>
        <div><dt>Contact</dt><dd>${escapeHtml(customer.email)}</dd></div>
        <div><dt>Owner / priority</dt><dd>${escapeHtml(customer.owner)} · ${escapeHtml(customer.priority)}</dd></div>
        <div><dt>Last contact / status</dt><dd>${escapeHtml(customer.last_contact)} · ${escapeHtml(customer.status)}</dd></div>
        <div><dt>Approval expires</dt><dd>${escapeHtml(runTimeLabel(operation.expires_at))}</dd></div>
        <div><dt>Reviewed version</dt><dd class="operation-digest" title="${escapeHtml(operation.payload_sha256)}">${escapeHtml(operation.payload_sha256.slice(0, 16))}</dd></div>
      </dl>
      <p class="operation-help ${operation.status === "verification_failed" || expired || uncertain ? "operation-warning" : ""}">${escapeHtml(uncertain ? "The response was interrupted. Check this saved request before retrying any action." : expired ? "The approval window has expired. Submit a new proposal to continue." : operationMessages[operation.status] || "Review the saved operation state.")}</p>
      ${operation.result?.id ? `<div class="operation-result">Saved follow-up: <strong>${escapeHtml(operation.result.id)}</strong>${operation.verified_at ? ` · Checked ${escapeHtml(runTimeLabel(operation.verified_at))}` : ""}</div>` : ""}
      ${operation.error_code ? `<p class="operation-warning">${escapeHtml(operationErrorMessage({message: operation.error_code}))}</p>` : ""}
      <details class="operation-history"><summary data-operation-history="${escapeHtml(operation.id)}">Execution history</summary><ol data-operation-events="${escapeHtml(operation.id)}"><li>Open to load recorded activity.</li></ol></details>`;
  } else if (secure) {
    review = '<p class="operation-help">This historical request has no bound review snapshot. Create a new proposal to approve and execute it.</p>';
  } else {
    review = `<div class="approval-meta">Idempotency key: ${escapeHtml(approval.idempotency_key)}</div>`;
  }
  return `
    <article class="approval-card" data-approval-id="${escapeHtml(approval.id)}" ${operation ? `data-operation-id="${escapeHtml(operation.id)}"` : ""}>
      <div class="approval-card-header"><div><h3>${escapeHtml(approval.title)}</h3><span class="approval-meta">${escapeHtml(approval.id)} · ${escapeHtml(approval.customer_id)} · Created by ${escapeHtml(approval.created_by)}</span></div>${stateBadge}</div>
      <p>${escapeHtml(approval.reason)}</p>
      ${review}
      ${buttons ? `<div class="approval-actions">${buttons}</div>` : ""}
    </article>`;
}

function renderApprovals() {
  const histories = new Map(Array.from($("#approval-list").querySelectorAll(".operation-history")).map((node) => {
    const events = node.querySelector("[data-operation-events]");
    return [events.dataset.operationEvents, { open: node.open, content: events.innerHTML }];
  }));
  $("#approval-list").innerHTML = state.approvals.map((item) => approvalCard(item)).join("") ||
    '<div class="panel empty">No approval requests yet. Create a proposal from the customer directory.</div>';
  $("#approval-list").querySelectorAll(".operation-history").forEach((node) => {
    const events = node.querySelector("[data-operation-events]");
    const previous = histories.get(events.dataset.operationEvents);
    if (previous) {
      node.open = previous.open;
      events.innerHTML = previous.content;
    }
  });
  $("#overview-approvals").innerHTML = state.approvals.filter((item) => item.status === "pending").slice(0, 3).map((item) => approvalCard(item, true)).join("") ||
    '<div class="empty">No pending approvals.</div>';
}

async function loadApprovals() {
  const data = await api("/approvals");
  state.approvals = data.items;
  renderApprovals();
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
    $("#intent-form").hidden = !data.intent_enabled || !can("agent.submit");
    $('#intent-provider option[value="compatible"]').disabled = modelOption.disabled;
    if (modelOption.disabled && $("#intent-provider").value === "compatible") clearIntent();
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

function renderEvidence(run, evidence) {
  if (session.mode === "demo") return "";
  const labels = {
    pending: "Waiting for the attempt to finish", not_captured: "Awaiting archive capture",
    not_available: "No attempt evidence", ready: "Saved", expired: "Retention period ended",
    pruned: "Expired archive removed", failed: "Archive capture needs attention",
    unavailable: "Evidence status is unavailable"
  };
  const download = evidence.status === "ready" && can("evidence.read")
    ? `<button class="button button-secondary" data-evidence-download="${escapeHtml(run.id)}" data-evidence-sha="${escapeHtml(evidence.archive_sha256)}" ${evidenceView.downloading.has(run.id) ? "disabled" : ""}>${evidenceView.downloading.has(run.id) ? "Preparing download…" : "Download evidence ZIP"}</button>` : "";
  return `<section class="evidence-card" aria-label="Execution evidence">
    <div class="evidence-heading"><h3>Execution evidence</h3><strong data-evidence-status="${escapeHtml(evidence.status)}">${escapeHtml(labels[evidence.status] || evidence.status)}</strong></div>
    <p class="muted-copy">${evidence.evidence_kind === "diagnostic" ? "Diagnostic record for an interrupted or failed attempt." : "Execution logs, recorded results, and available screenshots."}</p>
    ${evidence.size_bytes ? `<p class="muted-copy">${escapeHtml((evidence.size_bytes / 1024).toFixed(1))} KiB · Available until ${escapeHtml(runTimeLabel(evidence.expires_at))}</p>` : ""}
    ${evidence.archive_sha256 ? `<details><summary>Archive fingerprint</summary><code class="evidence-digest">${escapeHtml(evidence.archive_sha256)}</code></details>` : ""}
    ${download}
    ${download && run.result?.web && run.status === "verified" ? `<button class="button button-primary" data-page-replay data-evidence-download="${escapeHtml(run.id)}" data-evidence-sha="${escapeHtml(evidence.archive_sha256)}" ${evidenceView.downloading.has(run.id) ? "disabled" : ""}>下载网页回放</button>` : ""}
    ${!can("evidence.read") ? '<p class="muted-copy">An operator, approver, or administrator can download execution evidence.</p>' : ""}
    ${evidence.error_code ? `<p class="agent-error">${escapeHtml(evidence.error_code)}</p>` : ""}
  </section>`;
}

function renderAgentDetail(run, events, evidence) {
  const rows = run.result?.answer?.rows;
  const groups = Array.isArray(rows) ? [
    ["Customers", rows.filter((row) => !Object.hasOwn(row, "customer_id"))],
    ["Support tickets", rows.filter((row) => Object.hasOwn(row, "customer_id"))]
  ].filter(([, items]) => items.length) : [];
  const resultTable = groups.length ? groups.map(([label, items]) => {
    const columns = Object.keys(items[0]);
    return `<h4>${escapeHtml(label)}</h4>
    <div class="table-wrap"><table class="agent-result-table"><thead><tr>${columns.map((key) => `<th>${escapeHtml(key.replaceAll("_", " "))}</th>`).join("")}</tr></thead>
      <tbody>${items.map((row) => `<tr>${columns.map((key) => `<td>${escapeHtml(row[key])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }).join("")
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
    ${run.read_path === "pages" ? `<section class="page-read-summary" lang="zh-CN">
      <strong>隔离网页读取</strong>
      <span>${run.result?.web ? `已读 ${escapeHtml(run.result.web.pages)} 页 · 核对 ${escapeHtml(run.result.web.checked_sources)} 次来源 · SQL 匹配 ${escapeHtml(run.result.web.verified_rows)} 条` : "只读查询 · 仅展示通过核验的结果"}</span>
    </section>` : ""}
    <h3 class="agent-detail-heading">Query results</h3>
    ${run.result?.answer?.as_of ? `<p class="muted-copy">Dataset date: ${escapeHtml(run.result.answer.as_of)}</p>` : ""}${resultTable}
    ${renderEvidence(run, evidence)}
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
  const [record, events, evidence] = await Promise.all([
    api(`/api/agent/runs/${encodeURIComponent(runId)}`),
    api(`/api/agent/runs/${encodeURIComponent(runId)}/events`),
    session.mode === "demo" ? Promise.resolve({ evidence: {} })
      : api(`/api/agent/runs/${encodeURIComponent(runId)}/evidence`).catch((error) => {
        if (error.name === "AbortError" || error.status === 401 || error.status === 403 || error.status === 404) throw error;
        return { evidence: { status: "unavailable" } };
      })
  ]);
  if (version !== agentView.detailVersion || agentView.detailId !== runId || state.view !== "agent-runs") return;
  renderAgentDetail(record.run, events.items, evidence.evidence);
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function downloadEvidence(runId, expectedSha, replay = false) {
  if (!can("evidence.read") || session.mode === "demo" || evidenceView.downloading.has(runId)) return;
  const generation = session.generation;
  evidenceView.downloading.add(runId);
  document.querySelectorAll(`[data-evidence-download="${CSS.escape(runId)}"]`).forEach((button) => { button.disabled = true; });
  try {
    const response = await fetch(`/api/agent/runs/${encodeURIComponent(runId)}/evidence/${replay ? "replay" : "download"}`, {
      headers: { "X-Workspace-ID": session.workspaceId },
      credentials: "same-origin", cache: "no-store", signal: session.controller.signal
    });
    if (!currentScope(generation)) throw staleRequest();
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      if (!currentScope(generation)) throw staleRequest();
      if (response.status === 401) showLogin("Your session ended. Sign in again.");
      throw new Error(body.detail || `Download failed (${response.status})`);
    }
    const sha = response.headers.get("X-Evidence-SHA256");
    if (!/^[a-f0-9]{64}$/.test(sha || "") || sha !== expectedSha) throw new Error("Archive fingerprint changed. Refresh the task before downloading.");
    if (!response.body) throw new Error("The archive response was empty.");
    const reader = response.body.getReader();
    const chunks = [];
    let total = 0;
    while (true) {
      const { value, done } = await reader.read();
      if (!currentScope(generation)) { await reader.cancel(); throw staleRequest(); }
      if (done) break;
      total += value.byteLength;
      if (total > 64 * 1024 * 1024) { await reader.cancel(); throw new Error("Archive exceeds the download limit."); }
      chunks.push(value);
    }
    const blob = new Blob(chunks, { type: replay ? "application/octet-stream" : "application/zip" });
    const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
    const actual = [...new Uint8Array(digest)].map((value) => value.toString(16).padStart(2, "0")).join("");
    if (!currentScope(generation)) throw staleRequest();
    if (actual !== (replay ? response.headers.get("X-Replay-SHA256") : sha)) throw new Error(replay ? "回放文件校验失败，未保存文件。" : "Archive verification failed. No file was saved.");
    saveBlob(blob, replay ? `${runId}-replay.html` : `${runId}-evidence.zip`);
    notice(replay ? "网页回放已校验并下载。" : "Evidence archive verified and downloaded.");
  } catch (error) {
    reportError(error);
  } finally {
    if (currentScope(generation)) {
      evidenceView.downloading.delete(runId);
      agentView.detailHtml = null;
      if (agentView.detailId === runId) await loadAgentDetail(runId).catch(reportError);
    }
  }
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

const intentView = { preview: null, busy: false };

function clearIntent() {
  intentView.preview = null;
  intentView.busy = false;
  $("#intent-form").reset();
  $("#intent-result").textContent = "";
  updateIntentControls();
}

function updateIntentControls() {
  const { preview, busy } = intentView;
  const question = preview?.action === "clarify" && Boolean(preview.preview_id);
  const ready = preview?.action === "execute" && Boolean(preview.preview_id);
  $("#intent-instruction").readOnly = busy || Boolean(preview);
  $("#intent-provider").disabled = busy || Boolean(preview);
  $("#intent-answer").hidden = !question;
  $("#intent-reply").disabled = busy || !question;
  $("#intent-parse").hidden = Boolean(preview) && !question;
  $("#intent-parse").disabled = busy;
  $("#intent-parse").textContent = busy ? "解析中…" : question ? "补充并预览" : "预览条件";
  $("#intent-confirm").hidden = !ready;
  $("#intent-confirm").disabled = busy || !ready;
  $("#intent-clear").disabled = busy;
}

// Render every validated filter, including unrestricted fields. Model text is
// never HTML and never controls whether the confirmation button is enabled.
function describeIntent(goal) {
  const id = goal.customer_id || "全部客户";
  const priority = { high: "高", medium: "中", low: "低" }[goal.priority] || "不限";
  const inactive = goal.inactive_days == null || goal.inactive_days === 0 ? "联系时间不限" : `至少 ${goal.inactive_days} 天未联系`;
  const status = { open: "未结", closed: "已结" }[goal.status] || "全部状态";
  const segment = `客户优先级${priority} · ${inactive}`;
  const tickets = goal.high_priority_only ? "仅高优先级工单" : "工单优先级不限";
  switch (goal.kind) {
    case "customer_lookup": return `客户资料 · ${id}`;
    case "customer_segment": return `客户列表 · ${segment} · 不按工单筛选`;
    case "ticket_lookup": return `工单列表 · ${id} · ${status}`;
    case "customer_support_overview": return `客户资料及全部工单 · ${id}`;
    case "customer_followup_candidates":
      return `待跟进客户名单 · ${segment} · 至少 ${goal.min_open_tickets} 张未结工单 · ${tickets}`;
    default: throw new Error("无法显示条件，请使用下方表单。");
  }
}

async function previewIntent(event) {
  event.preventDefault();
  if (!can("agent.submit") || intentView.busy || $("#intent-form").hidden) return;
  const generation = session.generation;
  const previous = intentView.preview;
  if (previous && (previous.action !== "clarify" || !previous.preview_id)) return;
  const body = previous
    ? { preview_id: previous.preview_id, clarification: $("#intent-reply").value.trim() }
    : { instruction: $("#intent-instruction").value.trim(), provider: $("#intent-provider").value };
  intentView.busy = true;
  updateIntentControls();
  try {
    const preview = await api(`/api/agent/intents/${previous ? "clarify" : "preview"}`, {
      method: "POST", body: JSON.stringify(body)
    });
    const summary = preview.action === "execute" ? describeIntent(preview.goal)
      : preview.message + (preview.use_form ? " 请使用下方表单选择条件。" : "");
    $("#intent-result").textContent = summary;
    intentView.preview = preview;
  } catch (error) {
    if (!currentScope(generation)) return;
    if (previous) clearIntent();
    $("#intent-result").textContent = error.message;
  } finally {
    if (currentScope(generation)) {
      intentView.busy = false;
      updateIntentControls();
      if (!$("#intent-answer").hidden) $("#intent-reply").focus();
    }
  }
}

async function confirmIntent() {
  const preview = intentView.preview;
  if (!can("agent.submit") || intentView.busy || $("#intent-form").hidden ||
      preview?.action !== "execute" || !preview.preview_id) return;
  const generation = session.generation;
  intentView.busy = true;
  updateIntentControls();
  try {
    const result = await api("/api/agent/intents/confirm", {
      method: "POST", body: JSON.stringify({ preview_id: preview.preview_id })
    });
    clearIntent();
    notice(`只读查询已入队 · ${result.run.id}`);
    if (agentView.refresh) await agentView.refresh.catch(() => {});
    if (currentScope(generation)) await loadAgentRuns();
  } catch (error) {
    if (!currentScope(generation)) return;
    if ([403, 404].includes(error.status)) clearIntent();
    reportError(error);
  } finally {
    if (currentScope(generation)) {
      intentView.busy = false;
      updateIntentControls();
    }
  }
}

function updateAgentGoalFields(resetInstruction = true) {
  const kind = $("#agent-task-kind").value;
  const fieldGroups = [
    ["agent-segment-fields", ["customer_segment", "customer_followup_candidates"]],
    ["agent-customer-fields", ["customer_lookup", "customer_support_overview"]],
    ["agent-ticket-fields", ["ticket_lookup"]],
    ["agent-followup-fields", ["customer_followup_candidates"]]
  ];
  for (const [id, targetKinds] of fieldGroups) {
    const group = $(`#${id}`);
    group.hidden = !targetKinds.includes(kind);
    group.querySelectorAll("input, select").forEach((input) => { input.disabled = group.hidden || !can("agent.submit"); });
  }
  $("#agent-inactive-days").required = kind === "customer_followup_candidates";
  updateAgentInstruction(resetInstruction);
}

function updateAgentInstruction(force = false) {
  const kind = $("#agent-task-kind").value;
  let instruction;
  if (kind === "customer_segment") {
    const priority = $("#agent-priority").value;
    const days = $("#agent-inactive-days").value;
    instruction = `Find every ${priority ? `${priority}-priority ` : ""}customer${days !== "" ? ` who has not been contacted for at least ${days} days` : ""}. Return complete customer records and the dataset date.`;
  } else if (kind === "customer_followup_candidates") {
    const priority = $("#agent-priority").value;
    const days = $("#agent-inactive-days").value;
    const minimum = $("#agent-min-open-tickets").value;
    const highOnly = $("#agent-high-priority-only").value === "true";
    instruction = `Find every ${priority ? `${priority}-priority ` : ""}customer last contacted at least ${days} days ago with at least ${minimum} ${highOnly ? "high-priority " : ""}unresolved support tickets. Return complete customer records and the dataset date.`;
  } else if (kind === "customer_support_overview") {
    instruction = `Find customer ${$("#agent-customer-id").value.trim()} and all of their open and closed support tickets. Return complete customer and ticket records.`;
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
  } else if (kind === "customer_followup_candidates") {
    goal = {
      kind, priority: $("#agent-priority").value || null,
      inactive_days: Number($("#agent-inactive-days").value),
      min_open_tickets: Number($("#agent-min-open-tickets").value),
      high_priority_only: $("#agent-high-priority-only").value === "true"
    };
  } else if (["customer_lookup", "customer_support_overview"].includes(kind)) {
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
  operationView.proposal = null;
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
  const body = JSON.stringify({
    customer_id: $("#proposal-customer-id").value,
    title: $("#proposal-title").value,
    reason: $("#proposal-reason").value,
    ...(session.mode === "demo" ? { created_by: "Demo Operator" } : {})
  });
  if (!operationView.proposal || operationView.proposal.body !== body) {
    operationView.proposal = { body, key: `ui-${crypto.randomUUID()}` };
  }
  const submission = operationView.proposal;
  const button = $("#submit-proposal");
  button.disabled = true;
  try {
    const result = await api("/approvals", {
      method: "POST", headers: { "Idempotency-Key": submission.key }, body
    });
    operationView.proposal = null;
    $("#proposal-dialog").close();
    notice(result.created ? "Proposal submitted. No CRM record has been changed." : "Existing proposal returned.");
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    if (currentScope(generation) && error.name !== "AbortError" && !error.status) {
      notice("The response was interrupted. Retry the unchanged proposal to check the same saved request.", true);
    } else reportError(error);
  } finally {
    if (currentScope(generation)) button.disabled = !can("proposal.create");
  }
}

async function decideApproval(action, approvalId) {
  if (!can("approval.decide") || !["approve", "reject"].includes(action)) return;
  const approval = state.approvals.find((item) => item.id === approvalId);
  const operation = approval?.operation;
  if (session.mode === "secure" && (!operation || operationView.busy.has(operation.id))) return;
  const generation = session.generation;
  if (operation) operationView.busy.add(operation.id);
  renderApprovals();
  try {
    const result = await api(`/approvals/${encodeURIComponent(approvalId)}/${action}`, {
      method: "POST",
      body: JSON.stringify(session.mode === "demo"
        ? { approver: "Demo Operator" }
        : { payload_sha256: operation.payload_sha256 })
    });
    if (action === "approve") {
      notice(session.mode === "secure"
        ? "Request approved. No follow-up has been created; execution is a separate action."
        : result.verified
          ? `Approved. Follow-up ${result.followup.id} was independently verified.`
          : "Approved, but verification failed. Check the operation record.");
    } else notice("Proposal rejected. No follow-up was created.");
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    if (currentScope(generation) && error.name !== "AbortError") {
      notice(operationErrorMessage(error), true);
      if (!error.status || error.status >= 500) await loadApprovals().catch(reportError);
    }
  } finally {
    if (currentScope(generation)) {
      if (operation) operationView.busy.delete(operation.id);
      renderApprovals();
    }
  }
}

async function recoverOperation(operation) {
  const saved = await api(`/api/operations/${encodeURIComponent(operation.id)}`);
  if (saved.operation.payload_sha256 !== operation.payload_sha256) throw new Error("The saved request does not match the reviewed version.");
  // Recovery reads the existing ledger and may verify a committed record. It
  // never sends another execute request without a new, explicit user action.
  let result = { operation: saved.operation };
  if (["committed", "verification_failed"].includes(saved.operation.status)) {
    result = await api(`/api/operations/${encodeURIComponent(operation.id)}/verify`, {
      method: "POST", body: JSON.stringify({ payload_sha256: operation.payload_sha256 })
    });
  }
  operationView.uncertain.delete(operation.id);
  return result;
}

function operationNotice(operation) {
  if (operation.status === "verified") return `Saved follow-up ${operation.result.id} is independently verified.`;
  if (operation.status === "ready") return "No saved write was found. The approved request is ready for an explicit execution.";
  return operationMessages[operation.status] || "The saved operation state was refreshed.";
}

async function actOnOperation(action, operationId) {
  if (!["execute", "verify", "revoke", "recover"].includes(action)) return;
  if (!can(action === "revoke" ? "approval.decide" : "operation.execute")) return;
  const operation = state.approvals.find((item) => item.operation?.id === operationId)?.operation;
  if (!operation || operationView.busy.has(operationId)) return;
  const generation = session.generation;
  operationView.busy.add(operationId);
  renderApprovals();
  try {
    const result = action === "recover" ? await recoverOperation(operation) : await api(`/api/operations/${encodeURIComponent(operationId)}/${action}`, {
      method: "POST", body: JSON.stringify({ payload_sha256: operation.payload_sha256 })
    });
    operationView.uncertain.delete(operationId);
    notice(operationNotice(result.operation), result.operation.status === "verification_failed");
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    if (!currentScope(generation) || error.name === "AbortError") return;
    if ((action === "execute" || action === "recover") && (!error.status || error.status >= 500)) {
      operationView.uncertain.set(operationId, operation.payload_sha256);
      try {
        const recovered = await recoverOperation(operation);
        if (!currentScope(generation)) return;
        notice(operationNotice(recovered.operation), recovered.operation.status === "verification_failed");
        await Promise.all([loadApprovals(), loadFollowups()]);
      } catch (recoveryError) {
        if (currentScope(generation) && recoveryError.name !== "AbortError") notice("The saved outcome could not be checked. Use Check saved result; do not submit a new proposal for the same action.", true);
      }
    } else notice(operationErrorMessage(error), true);
  } finally {
    if (currentScope(generation)) {
      operationView.busy.delete(operationId);
      renderApprovals();
    }
  }
}

async function loadOperationHistory(operationId) {
  const selector = `[data-operation-events="${CSS.escape(operationId)}"]`;
  if (!document.querySelector(selector)) return;
  try {
    const data = await api(`/api/operations/${encodeURIComponent(operationId)}/events`);
    // A status refresh may have replaced the card while this read was in flight.
    const target = document.querySelector(selector);
    if (!target) return;
    target.innerHTML = data.items.map((event) => `<li><strong>${escapeHtml(String(event.kind || event.action || "Recorded").replaceAll("_", " "))}</strong><span>${escapeHtml(runTimeLabel(event.created_at))}${event.actor_id ? ` · ${escapeHtml(event.actor_id)}` : ""}</span>${event.code ? `<small>${escapeHtml(event.code)}</small>` : ""}</li>`).join("") || "<li>No recorded activity.</li>";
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
  const version = ++evidenceView.accessVersion;
  const [members, audit, evidence] = await Promise.all([
    api("/api/workspace/members"), api("/api/workspace/audit?limit=50"), api("/api/evidence/policy")
  ]);
  if (version !== evidenceView.accessVersion) return;
  $("#member-rows").innerHTML = members.items.map((member) => `
    <tr>
      <td><span class="customer-name">${escapeHtml(member.display_name)}</span><span class="subtext">${escapeHtml(member.username)} · ${escapeHtml(member.id)}</span></td>
      <td><select aria-label="Role for ${escapeHtml(member.username)}" data-member-role="${escapeHtml(member.id)}">${["viewer", "operator", "approver", "admin"].map((role) => `<option value="${role}" ${member.role === role ? "selected" : ""}>${role}</option>`).join("")}</select></td>
      <td><div class="member-actions"><button class="button button-secondary" data-member-save="${escapeHtml(member.id)}">Save role</button><button class="button button-quiet" data-member-remove="${escapeHtml(member.id)}">Remove access</button></div></td>
    </tr>`).join("");
  $("#audit-rows").innerHTML = audit.items.map((event) => `
    <tr><td>${escapeHtml(runTimeLabel(event.created_at))}</td><td>${escapeHtml(event.action)}</td><td>${escapeHtml(event.user_id || "—")}</td><td>${escapeHtml(event.outcome)}</td><td>${escapeHtml(event.target || "—")}</td></tr>`).join("") || '<tr><td colspan="5" class="empty">No recorded activity.</td></tr>';
  if (!evidenceView.retentionDirty) $("#evidence-retention-days").value = evidence.policy.retention_days;
  $("#evidence-policy-summary").textContent = `${(evidence.policy.stored_bytes / 1024 / 1024).toFixed(2)} MiB stored of ${(evidence.policy.quota_bytes / 1024 / 1024).toFixed(0)} MiB. Changes apply to newly saved archives.`;
}

async function manageEvidence(action, event) {
  event?.preventDefault();
  if (!can("evidence.manage") || session.mode === "demo" || evidenceView.busy) return;
  const generation = session.generation;
  evidenceView.busy = true;
  $("#evidence-controls").querySelectorAll("button").forEach((button) => { button.disabled = true; });
  try {
    if (action === "policy") {
      const retention = Number($("#evidence-retention-days").value);
      if (!Number.isInteger(retention) || retention < 1 || retention > 365) throw new Error("Choose a retention period from 1 to 365 days.");
      await api("/api/evidence/policy", { method: "PUT", body: JSON.stringify({ retention_days: retention }) });
      if (!currentScope(generation)) return;
      if ($("#evidence-retention-days").value === String(retention)) evidenceView.retentionDirty = false;
      notice("Retention period saved for future archives.");
    } else if (action === "preview" || action === "prune") {
      if (action === "prune" && !evidenceView.prunePreview) return;
      const result = await api("/api/evidence/prune", { method: "POST", body: JSON.stringify({ dry_run: action === "preview", limit: 100 }) });
      evidenceView.prunePreview = action === "preview" && result.count > 0 ? result : null;
      $("#evidence-prune-confirm").hidden = !evidenceView.prunePreview;
      $("#evidence-prune-result").textContent = action === "preview"
        ? `${result.count} expired archives can be removed in this batch. Active archives remain available.`
        : `${result.count} expired archives removed. Audit records and fingerprints are retained.${result.has_more ? " Preview another batch to continue." : ""}`;
    } else if (action === "audit") {
      const boundary = evidenceView.auditThrough === null ? "" : `&through_id=${evidenceView.auditThrough}`;
      const page = await api(`/api/evidence/audit/export?after_id=${evidenceView.auditCursor}&limit=1000${boundary}`);
      if (!currentScope(generation)) throw staleRequest();
      saveBlob(new Blob([JSON.stringify(page, null, 2) + "\n"], { type: "application/json" }), `${session.workspaceId}-evidence-audit-${evidenceView.auditCursor}.json`);
      evidenceView.auditCursor = page.has_more ? page.next_after_id : 0;
      evidenceView.auditThrough = page.has_more ? page.through_id : null;
      $("#evidence-audit-note").textContent = page.has_more
        ? "This page was exported. Click again to download the next page."
        : "Audit export complete. The next click starts a new export.";
    }
    await loadWorkspaceAccess();
  } catch (error) {
    reportError(error);
  } finally {
    if (currentScope(generation)) {
      evidenceView.busy = false;
      $("#evidence-controls").querySelectorAll("button").forEach((button) => { button.disabled = false; });
    }
  }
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
  const target = event.target.closest("[data-view], [data-propose], [data-decision], [data-run-detail], [data-cancel-run], [data-close-proposal], [data-member-save], [data-member-remove], [data-operation-action], [data-operation-history], [data-evidence-download]");
  if (!target || target.disabled) return;
  if (target.hasAttribute("data-close-proposal")) $("#proposal-dialog").close();
  if (target.dataset.view) setView(target.dataset.view);
  if (target.dataset.propose) openProposal(target.dataset.propose);
  if (target.dataset.decision) decideApproval(target.dataset.decision, target.dataset.id);
  if (target.dataset.operationAction) actOnOperation(target.dataset.operationAction, target.dataset.operationId);
  if (target.dataset.operationHistory) loadOperationHistory(target.dataset.operationHistory);
  if (target.dataset.runDetail) openAgentDetail(target.dataset.runDetail);
  if (target.dataset.evidenceDownload) downloadEvidence(target.dataset.evidenceDownload, target.dataset.evidenceSha, target.hasAttribute("data-page-replay"));
  if (target.dataset.cancelRun) cancelAgentTask(target.dataset.cancelRun);
  if (target.dataset.memberSave) updateMember(target.dataset.memberSave);
  if (target.dataset.memberRemove) updateMember(target.dataset.memberRemove, true);
});
$("#proposal-form").addEventListener("submit", submitProposal);
$("#intent-form").addEventListener("submit", previewIntent);
$("#intent-confirm").addEventListener("click", confirmIntent);
$("#intent-clear").addEventListener("click", clearIntent);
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
$("#evidence-retention-days").addEventListener("input", () => { evidenceView.retentionDirty = true; });
$("#evidence-retention-form").addEventListener("submit", (event) => manageEvidence("policy", event));
$("#evidence-prune-preview").addEventListener("click", () => manageEvidence("preview"));
$("#evidence-prune-confirm").addEventListener("click", () => manageEvidence("prune"));
$("#evidence-audit-export").addEventListener("click", () => manageEvidence("audit"));

updateAgentGoalFields(false);
bootstrapSession();
