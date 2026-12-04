# Round 7 — immutable approvals and recoverable local operations

This round completes the authenticated application's human-controlled follow-up
workflow: propose, review, approve, explicitly execute, and confirm the saved result.
Approval binds a specific payload and live authority; it does not perform a business
write. The browser agent, task queue, and worker capabilities remain read-only.

The write target is the synthetic CRM in the selected workspace's local SQLite
database. No external CRM, paid model, autonomous write tool, or production sandbox
is introduced by this round.

## Review contract

Creating a proposal returns an approval with an `operation` object. The server
constructs a canonical payload containing:

| Bound field | Meaning |
|---|---|
| Schema version and kind | Version 1, `followup.create` |
| Operation and approval IDs | Stable identities for execution and review |
| Workspace ID and `data_binding` | The selected workspace and exact database instance |
| Creator and authority stamp | Authenticated proposer, account version, membership version, and role |
| Customer ID and full snapshot | The exact customer row at proposal creation |
| Title and reason | The requested follow-up content and review context |
| Idempotency key | Creation retry identity, also bound to the authenticated creator |
| Expiry | One hour from proposal creation; approval does not renew it |

Canonical JSON uses sorted keys, compact separators, UTF-8, and rejects nonfinite
numbers. `payload_sha256` is the SHA-256 of those bytes. Responses retain the full
canonical payload so clients can recompute it; authority version numbers are
nonsecret metadata. Raw session/service tokens never enter that payload or ledger.

The approval and execution requests carry the reviewed digest. Neither accepts new
customer, title, reason, expiry, or execution-identity parameters. Changing a request
body cannot change an approved operation. SQL triggers also prevent normal updates
to payload fields and saved execution receipts. The digest is an integrity binding,
not a digital signature or protection against a host administrator rewriting data.

Before approval and first execution, the server compares the current customer row
to the complete saved snapshot. A change produces `source_changed`. An elapsed
lifetime produces `operation_expired`. In either case, create and review a new
proposal. Reusing the original creation key returns the original snapshot and
expiry; it does not refresh or reauthorize the proposal.

## Roles and current authority

| Action | Viewer | Operator | Approver | Admin |
|---|:---:|:---:|:---:|:---:|
| Read approvals, operations, results, and events | Yes | Yes | Yes | Yes |
| Propose a follow-up | — | Yes | — | Yes |
| Approve or reject | — | — | Yes | Yes |
| Execute an approved operation or recheck a saved result | — | Yes | — | Yes |
| Revoke an approved operation before execution | — | — | Yes | Yes |

An admin may both propose and approve, as in Round 6. This release does not require
two distinct people. The workflow supports separate operator and approver accounts
without changing that policy. HTTP compatibility labels such as `created_by` and
`approver` cannot replace the authenticated actor.

The identity catalog now persists an account authority version and a membership
authority version. Membership version records survive membership removal. Changing,
removing, or re-saving a membership advances its version; regranting the same role
does not revive old approval authority. Disabling/re-enabling an account or resetting
its password advances the account version. Changes to another workspace's membership
do not invalidate this workspace's stamp. Account-level changes apply across workspaces.

Positive approval verifies the proposer still has the exact recorded authority.
First execution verifies both proposer and approver authority, and the executor's
current `operation.execute` permission. The request's session is checked again
after acquiring the workspace write lock, including creation, decisions, committed
replays, verification, and revocation. Logout, expiry, demotion, and removal cannot
be bypassed by relying only on a stale HTTP dependency check.

The service first resolves its trusted workspace context, then locks identity
before workspace. The identity write transaction prevents a concurrent authority
change from committing between final authorization and the local business commit.
No registry lookup, network request, browser action, or model call runs while those
locks are held. This serializes local authority; it does not make the separate
identity and workspace files a distributed atomic transaction.

## States and write boundary

```mermaid
stateDiagram-v2
    [*] --> pending_approval
    pending_approval --> ready: approve exact payload
    pending_approval --> rejected: reject
    ready --> revoked: revoke before execution
    ready --> committed: execute and commit
    committed --> verified: matching readback
    committed --> verification_failed: missing or changed result
    verified --> verification_failed: later readback mismatch
    verification_failed --> verified: matching readback
```

| State | Meaning and allowed recovery |
|---|---|
| `pending_approval` | Proposal exists; no follow-up has been written |
| `ready` | Approved; an authorized operator may execute while authority, snapshot, and expiry remain valid |
| `rejected` | Decision is final; a new proposal is required |
| `revoked` | Execution authorization was revoked; no business write and no undo action |
| `committed` | Follow-up and immutable receipt were saved together; confirmation is pending |
| `verified` | Independent persisted readback matched the approved content and saved receipt |
| `verification_failed` | The saved record is missing or differs; preserve the receipt and investigate/recheck |

Expiry is a validation condition, not an extra persisted status. An operation may
still be `ready` when its lifetime has elapsed, but it can no longer first execute.
Rejecting pending work or revoking ready work is allowed even if the old proposer
has lost authority, so an authorized reviewer can close obsolete work safely.

The first execution uses one workspace transaction to insert the follow-up, set
the approval's follow-up reference, record the executor and full persisted receipt,
transition to `committed`, and append the event. The receipt identifies the exact
follow-up and includes its customer, title, open status, approval, idempotency key,
and creation time. The write key is derived from the operation ID. SQLite's single
writer transaction, the ledger state, and uniqueness constraints prevent concurrent
execute requests from creating two records for that operation.

Verification is a separate step. For a persistent workspace, it opens a fresh
read-only SQLite connection and compares the stored row to both the original
receipt and approved values. A verification event/state update never inserts,
repairs, deletes, or overwrites a business record. Rechecking a previously verified
operation can detect a later mismatch; verification describes the observed state,
not a permanent guarantee that nobody will modify the record.

## HTTP contract

All secure requests require the session and selected `X-Workspace-ID`. Mutations
also require the exact configured Origin and session `X-CSRF-Token`. Read-only
worker bearer capabilities cannot call any `/api/operations` route or write API.

| Method and path | Request / response |
|---|---|
| `POST /approvals` | Customer ID, title, reason; `Idempotency-Key` header; returns `approval` and `created` |
| `GET /approvals` | Returns approvals with nested `operation`; historical unbound rows have `operation: null` |
| `POST /approvals/{id}/approve` | `payload_sha256`; returns decision, operation, and `changed`; no follow-up write |
| `POST /approvals/{id}/reject` | Same digest; final rejection, no business write |
| `GET /api/operations/{id}` | Current operation and original receipt if committed |
| `GET /api/operations/{id}/events` | Ordered persisted operation events |
| `POST /api/operations/{id}/execute` | Only `payload_sha256`; performs at most the original local write, then attempts confirmation |
| `POST /api/operations/{id}/verify` | Only `payload_sha256`; confirms a committed result, never repeats the write |
| `POST /api/operations/{id}/revoke` | Only `payload_sha256`; revokes ready work, returns operation and `changed` |

For example, after obtaining the operation from the proposal and reviewing it, an
approval or execution request body is:

```json
{
  "payload_sha256": "THE_64_LOWERCASE_HEX_DIGEST_RETURNED_WITH_THE_REVIEWED_OPERATION"
}
```

The example is a placeholder, not a valid digest. The workbench supplies the real
digest automatically from the card being reviewed. Execution uses the operation ID
in its URL as the stable retry identity; submitting another operation is not recovery.

Execute/verify responses contain `operation`, `followup`, `created`, `verified`,
`verification_status`, and `error_code`. `followup` is the saved commit receipt.
`created: false` can mean a safely reused receipt. A receipt alone is not confirmation:
check `verified` and `verification_status` before claiming the result was verified.

Repeated identical decisions are idempotent for the original decision maker; a
different actor cannot replace that attribution. Repeated execution may be requested
by any currently authorized executor in the workspace, while preserving the original
executor and receipt. Once committed, old proposer/approver revocation or proposal
expiry does not prevent confirmation of existing facts. Current request authority,
workspace binding, digest, and ledger integrity are still required.

### Failure and recovery

| Situation | Behavior |
|---|---|
| Failure before workspace commit | Transaction rolls back without a follow-up or committed receipt |
| Response lost after commit | Query the same operation ID; the workbench reconciles and rechecks the saved result |
| Duplicate/concurrent execute | Return the original receipt, with no second follow-up |
| Database readback unavailable after commit | Return the known receipt with `verified: false`, `verification_status: pending`, and `verification_unavailable` |
| Missing or changed follow-up | Persist `verification_failed` with `followup_missing` or `followup_mismatch`; do not recreate or repair |
| Session expires during verification lock wait | Return 401 `session_invalid`; the committed receipt remains available after signing in again |
| Authority version no longer matches | 403 `authorization_revoked`; an unexecuted operation requires a new proposal and review |
| Payload differs / snapshot changes / lifetime expires | 409 `payload_mismatch`, `source_changed`, or `operation_expired`; no first write |
| Revoke after commit | 409 `operation_already_committed`; revocation is not an undo |
| Legacy approval lacks a bound operation | 409 `operation_unbound`; preserve history and resubmit |
| Corrupt payload or inconsistent ledger | 409 `operation_corrupt`; stop, preserve evidence, and investigate |

The UI distinguishes waiting for approval, ready, saved but awaiting confirmation,
verified, failed verification, revoked, and historical unbound work. It shows the
reviewed customer snapshot, content, expiry, digest, saved result, and operation
events. After a lost execution acknowledgement it queries the existing operation;
it does not automatically send another execute. Committed or failed-verification
cards offer recheck rather than a new business write. Workspace switching and
logout invalidate old in-flight UI requests using the existing generation boundary.

## Upgrade from Round 6

1. Stop old API and worker processes. Retain a consistent SQLite backup of the
   identity database, each workspace database, and evidence before upgrading.
2. Start the new application with the existing secure data directory. Identity
   schema `operation_authority` version 1 adds account versions and membership
   tombstones. Workspace schema `approved_operations` version 1 adds the ledger,
   events, and immutable-field triggers. Migrations use write transactions and
   preserve existing users, sessions, memberships, business data, and task records.
3. Sign in and inspect representative existing records. Old approvals remain
   historical and have no inferred operation, digest, authority, or expiry. A
   secure decision on them is refused; submit a fresh proposal for new execution.
4. Exercise propose → approve → execute → verify with a new synthetic follow-up.
   Confirm no follow-up appears at approval and exactly one appears after execution.

No new environment variable or model credential is required. Follow the Round 6
provisioning guide for accounts/workspaces. Do not run old application versions
against upgraded data; old code does not enforce the new authority protocol.

Explicit anonymous demo mode retains its historical approve-and-create behavior
for isolated synthetic fixtures and regression tests. Legacy store decision methods
refuse any approval already bound to a Round 7 operation, so they cannot bypass the
new protocol for those records. Secure mode never falls back to demo after a failure.

## Validation and boundaries

Acceptance tests cover immutable fields, digest recomputation, transactional rollback,
concurrent execution, restart recovery, expiry, source changes, authority withdrawal
and regrant, session expiry after lock waits, legacy migration, actor-aware
idempotency, workspace isolation, CSRF, capability restrictions, missing/mismatched
results, unavailable verification, and HTTP acknowledgement loss. Real Chromium
tests exercise separate roles, full workflow, reload, recovery, and mobile layout.
Cloud CI preserves JUnit, `operations-*.png` screenshots, existing workbench/security
screenshots, and the independent read-only OpsBench evaluation. Use the actual
commit SHA and completed Actions run when reporting outcomes.

Local transactional receipts do not provide exactly-once external side effects.
An external CRM can accept a write before its acknowledgement is lost; supporting
that requires connector-specific operation identity, readback, and reconciliation.
OS/network isolation, autonomous approved agent writes, federated identity/MFA,
production retention, deployment, and live-model quality remain separate milestones.

Design references: [OWASP transaction authorization](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html),
[SQLite transactions](https://www.sqlite.org/lang_transaction.html), and
[SQLite atomic commit](https://www.sqlite.org/atomiccommit.html). The implementation's
guarantee is limited to its stated application policy and local database boundary.
