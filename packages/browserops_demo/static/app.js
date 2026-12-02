const $ = (selector) => document.querySelector(selector);
const state = { customers: [], tickets: [], approvals: [], followups: [], view: "overview" };

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
})[char]);

const api = async (path, options = {}) => {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) }
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
};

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
    "agent-runs": ["Agent tasks", "Queue and inspect bounded read-only CRM Agent runs."],
    approvals: ["Approval queue", "Review each proposed write before it changes CRM data."],
    followups: ["Follow-up tasks", "Only approved proposals appear here."]
  };
  $("#page-title").textContent = headings[view][0];
  $("#page-description").textContent = headings[view][1];
  if (view === "customers") loadCustomers("customer");
  if (view === "tickets") loadTickets();
  if (view === "agent-runs") loadAgentRuns();
  if (view === "approvals") loadApprovals();
  if (view === "followups") loadFollowups();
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
        <td><button class="small-action" data-propose="${escapeHtml(customer.id)}">Propose follow-up</button></td>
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
        <td><button class="small-action" data-propose="${escapeHtml(customer.id)}">Propose</button></td>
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
  const buttons = approval.status === "pending" ? `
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

const runStatusLabel = (status) => ({
  queued: "Queued",
  running: "Running",
  verified: "Verified",
  completed_unverified: "Unverified",
  failed: "Failed"
}[status] || status);

async function loadAgentRuns() {
  const data = await api("/api/agent/runs?limit=30");
  $("#agent-run-list").innerHTML = data.items.map((run) => {
    const result = run.result;
    const answer = result?.answer?.rows;
    const summary = result
      ? `Tools: ${result.tools_executed ?? 0} · Model calls: ${result.model_calls ?? 0} · Rows: ${Array.isArray(answer) ? answer.length : "—"} · ${result.elapsed_seconds ?? "—"}s`
      : (run.error_code || "Waiting for worker");
    return `
      <article class="agent-run-card">
        <div class="agent-run-header">
          <div><strong>${escapeHtml(run.task_id)}</strong><small>${escapeHtml(run.id)} · ${escapeHtml(run.provider)} · ${escapeHtml(run.created_at)}</small></div>
          ${badge(run.status === "verified" ? "approved" : run.status === "failed" ? "rejected" : run.status === "queued" || run.status === "running" ? "pending" : "closed")}
        </div>
        <small>Status: ${escapeHtml(runStatusLabel(run.status))}</small>
        <div class="agent-run-result">${escapeHtml(summary)}</div>
        ${result?.grade ? `<small>Independent grade: ${result.grade.passed ? "PASS" : "FAIL"} · ${escapeHtml((result.grade.codes || []).join(", ") || "no errors")}</small>` : ""}
      </article>`;
  }).join("") || '<div class="empty">No Agent runs yet. Queue a read-only task to begin.</div>';
}

function updateAgentGoalFields() {
  const kind = $("#agent-task-kind").value;
  $("#agent-segment-fields").hidden = kind !== "customer_segment";
  $("#agent-customer-fields").hidden = kind !== "customer_lookup";
  $("#agent-ticket-fields").hidden = kind !== "ticket_lookup";
  const instruction = {
    customer_segment: "Find every high-priority customer who has not been contacted for at least 14 days. Return complete customer records and the dataset date.",
    customer_lookup: "Find customer CUST-0005 and return its complete customer record.",
    ticket_lookup: "Find all open support tickets for customer CUST-0005 and return complete ticket records."
  };
  $("#agent-instruction").value = instruction[kind];
}

async function submitAgentTask(event) {
  event.preventDefault();
  const kind = $("#agent-task-kind").value;
  let goal;
  if (kind === "customer_segment") {
    const days = $("#agent-inactive-days").value;
    goal = {
      kind,
      priority: $("#agent-priority").value || null,
      inactive_days: days === "" ? null : Number(days)
    };
  } else if (kind === "customer_lookup") {
    goal = { kind, customer_id: $("#agent-customer-id").value.trim() };
  } else {
    goal = {
      kind,
      customer_id: $("#agent-ticket-customer-id").value.trim() || null,
      status: $("#agent-ticket-status").value || null
    };
  }
  const button = $("#agent-submit");
  button.disabled = true;
  try {
    const response = await api("/api/agent/runs", {
      method: "POST",
      headers: { "Idempotency-Key": `ui-${crypto.randomUUID()}` },
      body: JSON.stringify({
        provider: $("#agent-provider").value,
        task: {
          task_id: $("#agent-task-id").value.trim(),
          instruction: $("#agent-instruction").value.trim(),
          goal
        }
      })
    });
    notice(response.created
      ? `Agent task queued: ${response.run.id}. Start the worker to execute it.`
      : `Existing Agent task returned: ${response.run.id}.`);
    await loadAgentRuns();
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function openProposal(customerId) {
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
        created_by: "Demo Operator"
      })
    });
    $("#proposal-dialog").close();
    notice(result.created ? "Proposal submitted. No CRM record has been changed." : "Existing proposal returned.");
    await Promise.all([loadApprovals(), loadFollowups()]);
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function decideApproval(action, approvalId) {
  const endpoint = `/approvals/${encodeURIComponent(approvalId)}/${action}`;
  try {
    const result = await api(endpoint, {
      method: "POST",
      body: JSON.stringify({ approver: "Demo Operator" })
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
    notice(error.message, true);
  }
}

async function refreshAll() {
  try {
    await Promise.all([loadSummary(), loadCustomers("overview"), loadApprovals(), loadFollowups()]);
    if (state.view === "tickets") await loadTickets();
    if (state.view === "customers") await loadCustomers("customer");
  } catch (error) {
    notice(error.message, true);
  }
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-view], [data-propose], [data-decision]");
  if (!target) return;
  if (target.dataset.view) setView(target.dataset.view);
  if (target.dataset.propose) openProposal(target.dataset.propose);
  if (target.dataset.decision) decideApproval(target.dataset.decision, target.dataset.id);
});
$("#proposal-form").addEventListener("submit", submitProposal);
$("#agent-task-form").addEventListener("submit", submitAgentTask);
$("#agent-task-kind").addEventListener("change", updateAgentGoalFields);
$("#refresh-agent-runs").addEventListener("click", () => loadAgentRuns().catch((e) => notice(e.message, true)));
$("#refresh-button").addEventListener("click", refreshAll);
$("#overview-priority").addEventListener("change", () => loadCustomers("overview").catch((e) => notice(e.message, true)));
$("#overview-inactive").addEventListener("change", () => loadCustomers("overview").catch((e) => notice(e.message, true)));
$("#customer-priority").addEventListener("change", () => loadCustomers("customer").catch((e) => notice(e.message, true)));
$("#customer-inactive").addEventListener("change", () => loadCustomers("customer").catch((e) => notice(e.message, true)));
$("#customer-search").addEventListener("input", () => loadCustomers("customer").catch((e) => notice(e.message, true)));
$("#ticket-status").addEventListener("change", () => loadTickets().catch((e) => notice(e.message, true)));

refreshAll();
