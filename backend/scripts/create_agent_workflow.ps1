# backend/scripts/create_agent_workflow.ps1
#
# Creates a global automation that runs the PELDRUN agent on each
# inbound Telegram message. The agent summarizes the message text and
# the result is delivered back via Telegram.
#
# Prerequisites:
#   - Server running on http://localhost:8088
#   - A published workflow will be auto-created in step 2
#   - The automation uses "test" model placeholder; replace
#     $ProviderId / $ModelId with your real vault entry.
#
# Usage:
#   .\backend\scripts\create_agent_workflow.ps1
#   .\backend\scripts\create_agent_workflow.ps1 -ConnectionId <telegram-conn-uuid>

param(
    [string]$ProviderId = "lmstudio",
    [string]$ModelId = "test",
    [string]$TelegramConnectionId = ""
)

$ErrorActionPreference = "Stop"
$baseUrl = "http://localhost:8088/api/automation/v1"
$baseUrlV2 = "http://localhost:8088/api/automation/v2"

# ── 1. Create the automation ─────────────────────────────────────
Write-Host "`n[1/3] Creating automation..." -ForegroundColor Cyan
$automationBody = @{
    name             = "agent-summarize-test"
    scope_type       = "global"
    workflow_version = 1
    provider_id      = $ProviderId
    model_id         = $ModelId
    concurrency      = @{ on_overlap = "skip" }
    triggers         = @(
        @{
            type   = "event"
            kind   = "event"
            source = "telegram.message.received"
        }
    )
} | ConvertTo-Json -Depth 10

$automation = Invoke-RestMethod `
    -Method Post `
    -Uri "$baseUrl/automations" `
    -ContentType "application/json" `
    -Body $automationBody
$automationId = $automation.automation_id
Write-Host "  Created: $automationId" -ForegroundColor Green

# ── 2. Save the workflow graph (trigger -> agent.run) ────────────
Write-Host "`n[2/3] Saving workflow graph..." -ForegroundColor Cyan

# Build agent.run parameters. If a Telegram connection is supplied,
# pass it through so the agent could send messages; otherwise, keep
# it minimal (agent just produces text output).
$agentParams = @{
    prompt = "Summarize the following Telegram message in one short paragraph. Message: {{trigger.content}}"
    allowed_tools = @()
    max_steps = 5
    temperature = 0.2
}
if ($TelegramConnectionId) {
    $agentParams.allowed_tools = @("telegram_send")
}

# The v2 graph endpoint accepts a FLAT body: {schema_version, nodes, edges}.
# (The historical nested {graph: {...}} shape is rejected by the
# Pydantic model as "extra_forbidden".)
$graphBody = @{
    schema_version = 2
    nodes          = @(
        @{
            id         = "trigger_1"
            type_id    = "core.trigger.start"
            version    = 1
            parameters = @{}
            position   = @{ x = 0; y = 0 }
        },
        @{
            id         = "agent_1"
            type_id    = "agent.run"
            version    = 1
            parameters = $agentParams
            position   = @{ x = 250; y = 0 }
        },
        @{
            id         = "end_1"
            type_id    = "core.end"
            version    = 1
            parameters = @{}
            position   = @{ x = 500; y = 0 }
        }
    )
    edges          = @(
        @{
            id             = "e1"
            source_node_id = "trigger_1"
            source_handle  = "main"
            target_node_id = "agent_1"
            target_handle  = "input"
        },
        @{
            id             = "e2"
            source_node_id = "agent_1"
            source_handle  = "success"
            target_node_id = "end_1"
            target_handle  = "input"
        }
    )
} | ConvertTo-Json -Depth 20

try {
    $saved = Invoke-RestMethod `
        -Method Put `
        -Uri "$baseUrlV2/workflows/$automationId/graph" `
        -ContentType "application/json" `
        -Body $graphBody
    Write-Host "  Graph saved: version=$($saved.version)" -ForegroundColor Green
} catch {
    Write-Host "  FAILED: $($_.ErrorDetails.Message)" -ForegroundColor Red
    exit 1
}

# ── 3. Publish the workflow ──────────────────────────────────────
Write-Host "`n[3/3] Publishing workflow..." -ForegroundColor Cyan
try {
    $published = Invoke-RestMethod `
        -Method Post `
        -Uri "$baseUrlV2/workflows/$automationId/publish"
    Write-Host "  Published version: $($published.published_version)" -ForegroundColor Green
    Write-Host "  Previous version:  $($published.previous_version)" -ForegroundColor Green
} catch {
    Write-Host "  Publish FAILED: $($_.ErrorDetails.Message)" -ForegroundColor Red
    exit 1
}

Write-Host "`n✅ Ready. Automation: $automationId" -ForegroundColor Green
Write-Host "   Send a Telegram message to trigger the agent." -ForegroundColor Green
Write-Host "`nWatch logs:" -ForegroundColor Yellow
Write-Host "   Get-Content D:\AI\peldrun\backend.log -Wait -Tail 0 | Select-String 'run_worker|agent|graph_executor'"
