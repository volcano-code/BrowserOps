# BrowserOps Product Requirements Document

## Product

BrowserOps is a controlled browser-operations platform for business teams. Users describe an operational goal in natural language; the system gathers information from authorized web applications, prepares a proposed action, asks for approval before side effects, executes approved actions, independently verifies the outcome, and produces an auditable report.

## Initial customer and workflow

**Initial workflow:** CRM + customer-support operations.

A customer-operations user needs to identify high-priority customers who have not been contacted recently, review their open support tickets, prepare a follow-up recommendation, and create a CRM follow-up task only after approval.

### Users

- Customer-success and sales-operations staff.
- Customer-support operations staff.
- A workspace administrator who configures allowed systems and permissions.

### User journey

1. User opens the BrowserOps task center.
2. User specifies a customer segment and an inactivity window.
3. BrowserOps retrieves customer and ticket records from authorized systems.
4. BrowserOps presents a prioritized worklist and explains the evidence for each recommendation.
5. User proposes a follow-up and reviews its target, title, and reason.
6. A user with approval permission approves or rejects the proposal.
7. The executor performs the approved action with an idempotency key.
8. An independent verifier re-reads the resulting record and checks its postconditions.
9. BrowserOps presents the final status and audit evidence.

The current Demo SaaS implements the data and approval workflow with deterministic fixtures. It is not yet an autonomous LLM agent and does not connect to external CRM products.

## Functional requirements

### FR-1: Customer worklist
- List customers with stable IDs, priority, status, owner, and last-contact date.
- Filter by priority and inactivity window.
- Provide customer detail and related support tickets.

### FR-2: Support-ticket context
- List tickets and filter by status or customer.
- Associate every ticket with an existing customer.
- Show ticket title, priority, status, and creation date.

### FR-3: Follow-up proposal
- A proposal contains customer ID, title, reason, creator, creation time, and idempotency key.
- Proposal creation must not itself modify CRM business data.
- Repeated submission with the same idempotency key returns the original proposal.

### FR-4: Human approval
- Only pending proposals can transition to approved or rejected.
- Approval records the approver and decision time.
- Approval is idempotent.
- Rejection must not create a follow-up.

### FR-5: Controlled write and verification
- A follow-up is created only as the consequence of an approved proposal.
- A stable operation key prevents duplicate follow-ups.
- The verifier reads the stored follow-up independently and checks customer ID, title, and status.
- Unknown outcomes must not be blindly retried.

### FR-6: Auditability
- Preserve proposal, decision, follow-up, and verification state.
- Return explicit statuses rather than treating model-generated text as proof of success.

## Non-functional requirements

- Python 3.12 supported runtime.
- Reproducible dependencies and CI.
- SQLite for local/demo and cloud CI; PostgreSQL for multi-user deployment.
- No paid model API calls in CI.
- No secrets in repository, fixtures, screenshots, or logs.
- Read-only operations are the default; writes require approval.
- Deterministic test fixtures and repeatable reset.
- Clear separation between demo-only behavior and production security controls.

## Non-goals for v1

- Arbitrary unattended operation on public websites.
- Payments, deletion, sending external email, or irreversible actions.
- Storing production credentials in browser-agent prompts.
- Multi-agent orchestration, reinforcement learning, or autonomous self-modifying workflows.
- Claiming compatibility with every website.
- Treating a demo approval endpoint as enterprise identity or authorization.

## Acceptance criteria for the first vertical slice

1. Customer and ticket pages load from the demo application.
2. Priority and inactivity filters return deterministic records.
3. A follow-up proposal can be created without changing follow-up records.
4. An approved proposal creates exactly one follow-up.
5. Repeating approval does not create a duplicate.
6. A rejected proposal creates no follow-up.
7. The result is independently re-read and verified.
8. All behavior is covered by provider-free automated tests.
9. GitHub Actions runs tests, lint, type checks, and OpsBench fixture validation.
10. No local GPU or paid API is required for CI.
