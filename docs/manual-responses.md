# Disable or restore a detected access key

This feature requires matching builds of MCP and Core, plus Fleet Manager
for a managed Core. It starts disabled. The owner must configure a separate
response role for each operator. Existing observer credentials continue to
serve reads.

## Configure the connection

1. **Core owner** — review the IAM operator section of Core's
   `docs/iam-management.md`. Select one Core, a stable workspace binding and
   a requester. Assign a separate peer with a different IAM role by default.
   Use one source role per person and retain the identity provider audit.
   A second session for the same role cannot act as a peer. Never allow one
   person to assume both roles.
2. **Fleet owner** — for a registered Core, follow Fleet Manager's
   `docs/manual-responses.md`. Use a separate `infra/manual-operator-grant.yml`
   stack per operator. The local response profile assumes the stack's
   `OperatorCallerArn`. Core pins the corresponding relay. Do not use the
   platform's trusted service role for MCP.
3. **MCP operator** — start with an [IAM connection](iam-connections.md)
   that can read the deployment and, in Fleet, the selected registration.
   Keep the normal AWS profile separate from the new dedicated response
   profile. Delegated identities and legacy API keys cannot use these tools.
   Configure a separate client entry that supports MCP form elicitation
   and shows the confirmation to a person. If using the installer, start
   from the **Other client** export and edit the imported client entry.
   Keep the managed file unchanged. The installer checks discovery and
   reads only. It does not verify execution permission.

| Client environment variable | Value |
| --- | --- |
| `OPENCDR_MCP_PROFILE` | `responder` or `administrator` |
| `OPENCDR_RESPONSE_PROFILE` | Named AWS profile for just this operator and deployment |
| `OPENCDR_RESPONSE_WORKSPACE_ID` | The 64 lowercase hex characters configured on Core as `ManualResponseWorkspaceId` |
| `OPENCDR_RESPONSE_AGENT_ID` | Standalone only. Match `ManualResponseAgentId`. In Fleet, omit this variable and pass one explicit `agent_id` on each tool call. |

Each operator should run a separate client with their own profile.
Never put credentials, full access key IDs or the Control Plane connection
JSON into a prompt. An MCP host can answer forms programmatically. Only
connect a host you trust to require a human decision. Core independently
checks the authenticated roles, evidence and approval policy.

## Review and run

1. **Requester** — use `opencdr_response_prepare` with the Core detection ID
   and a choice. Choose `created-key` for the new key in a successful
   CreateAccessKey event or `actor-key` for the IAM user's key that made
   the request. Core resolves the IAM user and key. Check the account,
   Region, stage, agent, user and last four characters. Preparing saves a
   review and leaves the key unchanged.
2. **Peer** — if the state is `awaiting_approval`, check the same request
   using `opencdr_response_status`. Confirm the exact `request_id` and
   `review_digest` with `opencdr_response_approve`. Approval alone leaves
   the key unchanged.
3. **Requester** — once the review is `ready`, use
   `opencdr_response_execute` with the same ID and digest and confirm the
   action in the form. The review expires five minutes after preparation.
   Disabling a key can interrupt workloads.
4. **Verify** — check for `state=succeeded` and `verified=true`. Core checks
   the key in IAM after the change. Use `opencdr_response_status` with
   the same request ID for a lost reply or a pending result.

### Rollback

Use `opencdr_response_rollback_prepare` with `original_request_id` set to
the verified disable request ID when `reversible=true`. Check the key and review
any independent changes with the AWS owner first. Restoring a compromised
key can give an attacker access again. Follow steps 2–4 with the **new**
request ID and digest to review and verify the rollback.

### If the result is uncertain

Do not repeat the command or start a replacement to test the first one.
Ask the Core owner to reconcile the original request with IAM and CloudTrail.
MCP reserves each approval and execution before sending it. Empty files
under `~/.config/opencdr/mcp-response-claims/` have hashed names and prevent
a second submission from the same home directory after a restart. A local
reservation does not establish that Core received a command. Core owns
the execution record and protects the key across clients.

The legacy `opencdr_ir_actions_rollback` applies to older automated actions.
It cannot restore a key through this workflow.
