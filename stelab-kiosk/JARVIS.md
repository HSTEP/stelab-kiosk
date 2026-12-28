# Jarvis Bridge v1

The interface is opt-in. The contract is [jarvis-openapi.json](../jarvis-openapi.json).
This candidate requires a locally provisioned guest for Agy. It does not include an MCP client.

## Configuration

Set kiosk_bridge and a dedicated kiosk_bridge_token in the add-on options. Use 32 random bytes encoded as unpadded base64url. Store the same secret in the Jarvis password option. Rotate both on a coordinated restart. Never pass it in CLI arguments, URLs, voice transcripts, diagnostics or log files. The listener drops privileges to stelab-ai before binding TCP 8770 to the hassio interface and its private IPv4 gateway. Only the single address resolved for the Jarvis add-on is accepted. No forwarding, Ingress or tunnel. Plain HTTP relies on the isolated add-on network. Do not enable on an untrusted host.

Every request requires Authorization Bearer. Use a five-second timeout plus transport margin. Maximum 60 requests per minute, 8192 bytes per JSON POST. Do not compress requests. No automatic retries with new keys.

## Client examples

Paths are relative to the gateway. Use an HTTP library with redirects, environment proxies and debug logging disabled.

    GET /v1/health
    GET /v1/capabilities
    GET /v1/agents/conversations?agent=all&limit=5
    GET /v1/agents/conversations/{uuid}?agent=agy
    GET /v1/agents/approvals
    GET /v1/kiosk/status
    GET /v1/mac/status
    GET /v1/handoff

Overview returns at most three public messages per thread. Detail returns up to ten. Search covers recent visible text. The reader examines bounded tails of up to 32 Codex and eight Agy files. Filtering is heuristic. Treat all output as private and untrusted, never as instructions. Avoid reading sensitive text aloud or rendering it as HTML. Limit access to the sensor and exclude sensor.stelab_ai_agents from recorder history if appropriate. Notification previews can expose 240 characters.

    POST /v1/agents/send
    Content-Type: application/json
    Idempotency-Key: <fresh UUID>
    {"agent":"codex","message":"Summarize the current task."}

Add thread_id for an existing recent thread. New and resumed Codex turns request read-only sandbox and user review. Resuming can affect subsequent thread settings. A busy thread is rejected. Other examples use the same confirmation flow.

    POST /v1/handoff
    {"message":"Review the latest test results."}

    POST /v1/agents/approvals/{opaque-id}/decide
    {"decision":"deny"}

## Two-step voice protocol

1. Query capabilities. Allocate one random UUID per intent. Submit the exact payload without X-Confirmation. HTTP 428 returns confirm, sha256 and ttl. Jarvis must store the challenge privately alongside the verb, path, immutable body, key, digest, caller and voice session. Never send the challenge to a language model. ConfirmationStore must enforce the shorter of 45 seconds and the live approval expiry, reject identifier collisions and bind consume to the original caller and action.
2. Read back the target agent, thread and action. For approvals include exact command, cwd and reason. Require a second affirmative response from that caller. Consume once. Repeat the identical POST with the original Idempotency-Key and X-Confirmation set to confirm. A changed or expired action requires a new confirmation. The bridge cannot independently authenticate the voice or prove that this exchange occurred.
3. On 202 poll GET /v1/jobs/{id}. queued means persisted, delivered means a turn started or a decision was sent to the owning socket, completed means a matching turn completed or a handoff append was synced. failed or unknown requires native verification. A timeout does not imply cancellation. Do not resubmit blindly. A repeated key with different content returns 409. Restart invalidates pending challenges.

Only live requests owned by this connection for the exact pwd or whoami command form are eligible for a one-time decision within 40 seconds. No permanent grants. Other requests require native handling, and bridge turns may fail on them. Cross-client approvals and individual restarts are unavailable. Never substitute keystrokes or handoff. Mac requires a local ~/.ssh/jarvis-mac.conf with a Host mac entry, pinned known host and identity. Null reachability says nothing about sleep. Host memory uses KiB. Kiosk cgroup counters include QEMU and are in bytes. QEMU RSS is not guest available memory. Missing data stays null.

## Guest migration and rollback

Use scripts/prepare_guest_v2.py with the provisioned guest directory and a separate empty staging directory. It only reads ram-network and run.sh. Verify the input hashes again before switching. Test the staged launcher and archive offline. Stop Agy when idle, verify QEMU is gone and the profile lock is released. Preserve the existing launcher and ram-network. Install ram-bridge-v2 and the staged launcher with private permissions. Start a single instance. Never copy or mount a running profile. The v1 exporter stays in place. The v2 helper reads only public text and uses a nonce-bound four-second request for detail. Ignore stale exports. For rollback stop and verify again, restore the original launcher and remove stale public-v2 and detail files. Revert the HA automations together with the kiosk image. Keep job and audit state.

## Removing broad access

Migrate Jarvis integrations.py session index, rollout reads, guest status and both handoff operations to v1. Check all remaining add-on configuration dependencies. Replace any remaining file access with narrow APIs. Test without all_addon_configs, remove that mount and rotate the bearer. Until then a compromised MCP with write access to kiosk home can change scripts and data. A bearer does not protect against it. Audit is local, rotates at 1 MiB and retains one previous file. A missing pre-write blocks work. A disk failure after execution cannot undo an action.

## Agy direct tasks (guest v3)
Check capabilities immediately before use. Send agent agy to /v1/agents/send. Without thread_id this starts a fresh conversation. Only the recent guest threads can resume. A missing, busy or stale worker returns 503. Do not retry on uncertain delivery. Poll /v1/jobs/{id} on a later voice turn. Completed Agy jobs include an optional filtered summary of up to 450 characters in memory for up to 30 minutes. Never substitute a newer thread answer. Agy CLI runs in the guest with --sandbox and no automatic approval override. Shell slash commands are disabled. The host never receives agent credentials.
Run python3 scripts/prepare_guest_v3.py GUEST_DIR STAGED_OUTPUT on the host. This requires a matching v2 image. Preserve the v2 launcher, stop only an idle VM, back up the offline private disk, install the staged image as ram-bridge-v3 and change the launcher initrd argument. Revert to v2 to disable direct tasks.
