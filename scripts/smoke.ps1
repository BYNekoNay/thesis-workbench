<#
.SYNOPSIS
    离线冒烟：临时 SQLite 库 + alembic 迁移 + worker 探测 + 真起 API 打健康检查。

    全程不联网、不需要 Redis/Postgres/LibreOffice，用来证明“骨架真的能跑”。
    能力缺失（LibreOffice、Redis）会被如实报告，不算失败。

.EXAMPLE
    pwsh -File scripts/smoke.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 8123
)

. "$PSScriptRoot/common.ps1"

$root = Enter-Repo
$venv = Get-VenvPython
if (-not $venv) { throw "缺少 .venv：先运行 pwsh -File scripts/bootstrap.ps1" }

$tempDir = Join-Path $root 'var\smoke'
New-Item -ItemType Directory -Force -Path $tempDir | Out-Null
$dbPath = Join-Path $tempDir 'smoke.db'
$apiOut = Join-Path $tempDir 'api.out.log'
$apiErr = Join-Path $tempDir 'api.err.log'
foreach ($path in @($dbPath, $apiOut, $apiErr)) {
    if (Test-Path $path) { Remove-Item $path -Force -ErrorAction SilentlyContinue }
}

$env:TSW_APP_ENV = 'ci'
$env:TSW_DATABASE_URL = "sqlite:///$($dbPath -replace '\\', '/')"
$env:TSW_REDIS_URL = ''
$env:TSW_MODEL_PROVIDER = 'mock'
$env:TSW_LOG_LEVEL = 'warning'

$process = $null
$recap = $null
$steps = [System.Collections.Generic.List[object]]::new()

function Add-Step {
    param([string]$Name, [bool]$Ok, [string]$Detail)
    $steps.Add([ordered]@{ name = $Name; ok = $Ok; detail = $Detail })
    $color = if ($Ok) { 'Green' } else { 'Red' }
    Write-Host ("[{0}] {1} — {2}" -f ($(if ($Ok) { '通过' } else { '失败' })), $Name, $Detail) -ForegroundColor $color
}

try {
    Write-Step "迁移临时库（$dbPath）"
    $code = Invoke-RepoPython -Arguments @('-m', 'alembic', '-c', 'apps/api/alembic.ini', 'upgrade', 'head')
    Add-Step -Name 'alembic upgrade head' -Ok ($code -eq 0) -Detail "exit=$code"

    Write-Step "校验迁移产物"
    # 独立脚本而不是内联 python -c：PS 5.1 会把 SQL 里的引号当参数分隔符吃掉。
    $schemaJson = & $venv scripts/db_check.py $dbPath
    $schemaCode = $LASTEXITCODE
    Add-Step -Name 'schema 基线' -Ok ($schemaCode -eq 0) -Detail ($schemaJson -join ' ')

    Write-Step "探测 worker 队列后端"
    $workerJson = & $venv -m workers.main probe
    $workerCode = $LASTEXITCODE
    Add-Step -Name 'worker probe' -Ok ($workerCode -eq 0) -Detail $workerJson

    Write-Step "启动 API（127.0.0.1:$Port）"
    $process = Start-Process -FilePath $venv `
        -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', $Port, '--log-level', 'warning') `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $apiOut -RedirectStandardError $apiErr

    $health = $null
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        Start-Sleep -Milliseconds 500
        if ($process.HasExited) { break }
        try {
            $health = Invoke-JsonApi -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
            break
        } catch {
            $health = $null
        }
    }

    if (-not $health) {
        $tail = if (Test-Path $apiErr) { Get-Content $apiErr -Tail 20 | Out-String } else { '' }
        throw "30 秒内没拿到 /api/v1/health。stderr: $tail"
    }

    $checks = $health.checks
    Add-Step -Name 'GET /api/v1/health' -Ok ($checks.api.status -eq 'ok') -Detail "status=$($health.status) version=$($health.version)"
    Add-Step -Name 'db 必检项' -Ok ($checks.db.status -eq 'ok') -Detail $checks.db.detail
    Add-Step -Name 'redis 按设计未启用' -Ok ($checks.redis.status -eq 'disabled') -Detail $checks.redis.detail
    Add-Step -Name 'model=mock 离线' -Ok ($checks.model.status -eq 'ok') -Detail $checks.model.detail

    $ready = $null
    try {
        $ready = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/v1/health/ready" -UseBasicParsing -TimeoutSec 3
        Add-Step -Name 'GET /health/ready' -Ok ($ready.StatusCode -eq 200) -Detail "HTTP $($ready.StatusCode)"
    } catch {
        Add-Step -Name 'GET /health/ready' -Ok $false -Detail $_.Exception.Message
    }

    $openapi = $null
    try {
        $openapi = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/openapi.json" -UseBasicParsing -TimeoutSec 3
        Add-Step -Name 'GET /openapi.json' -Ok ($openapi.StatusCode -eq 200) -Detail "HTTP $($openapi.StatusCode)"
    } catch {
        Add-Step -Name 'GET /openapi.json' -Ok $false -Detail $_.Exception.Message
    }

    # 能力缺口必须可见：LibreOffice 未装时状态应是 unavailable，而不是假装 ok。
    Add-Step -Name 'libreoffice 缺口如实报告' `
        -Ok ($checks.libreoffice.status -in @('ok', 'unavailable', 'error')) `
        -Detail "$($checks.libreoffice.status): $($checks.libreoffice.detail)"

    # ---------------- 工具注册表与模型网关 ----------------
    Write-Step "工具注册表与模型网关"
    $catalog = Invoke-JsonApi -Uri "http://127.0.0.1:$Port/api/v1/tools"
    $toolNames = @($catalog.tools | ForEach-Object { $_.name })
    Add-Step -Name 'GET /api/v1/tools' `
        -Ok ($toolNames -contains 'mock.inspect_document') `
        -Detail "tools=$($toolNames -join ',')"

    $modelInfo = Invoke-JsonApi -Uri "http://127.0.0.1:$Port/api/v1/model/info"
    Add-Step -Name 'GET /api/v1/model/info' `
        -Ok ($modelInfo.provider -eq 'mock' -and $modelInfo.external -eq $false) `
        -Detail "provider=$($modelInfo.provider) external=$($modelInfo.external) configured=$($modelInfo.configured)"

    # ---------------- 模板→规则→审计闭环（U-004 + U-005） ----------------
    Write-Step "模板 → 规则确认 → 审计闭环"
    $uploadJson = & $venv scripts/smoke_upload.py "http://127.0.0.1:$Port"
    $uploadCode = $LASTEXITCODE
    $upload = $null
    try { $upload = $uploadJson | ConvertFrom-Json } catch { $upload = $null }
    if ($null -ne $upload) {
        Write-Host ('upload-debug: ' + (ConvertTo-Json -InputObject $upload -Compress -Depth 6))
        Add-Step -Name '上传模板与论文并解析' `
            -Ok ($uploadCode -eq 0 -and $upload.ok -eq $true) `
            -Detail "status=$($upload.status) artifacts=$($upload.artifacts -join ',')"
        Add-Step -Name '确认链路' `
            -Ok (($upload.confirmations -join ',') -eq 'task_plan,inspection_review,rule_batch') `
            -Detail "confirmations=$($upload.confirmations -join ',')"
        Add-Step -Name '规则包已确认' `
            -Ok ($upload.rule_pack.status -eq 'confirmed' -and $upload.rule_pack.rules -ge 10) `
            -Detail "pack=$($upload.rule_pack.id)@$($upload.rule_pack.version) rules=$($upload.rule_pack.rules)"
        Add-Step -Name '审计报告可定位' `
            -Ok ($upload.audit_counts.P1 -ge 4 -and $upload.findings -ge 5) `
            -Detail "P0=$($upload.audit_counts.P0) P1=$($upload.audit_counts.P1) P2=$($upload.audit_counts.P2) checksum=$($upload.audit_checksum)"
    } else {
        Add-Step -Name '上传模板与论文并解析' -Ok $false -Detail "输出无法解析：$uploadJson"
    }

    # ---------------- Agent 闭环：一句目标 -> 两次确认 -> 完成 ----------------
    Write-Step "Agent 闭环演示（创建任务 -> 确认 -> 完成）"
    $base = "http://127.0.0.1:$Port/api/v1/tasks"
    $task = Invoke-JsonApi -Method Post -Uri $base -Body '{"goal":"按学校模板检查论文格式"}'
    Add-Step -Name '创建任务' `
        -Ok ($task.task.status -eq 'awaiting_confirmation') `
        -Detail "status=$($task.task.status) steps=$($task.steps.Count) artifacts=$($task.artifacts.Count)"
    Add-Step -Name '计划产物标注 mock' `
        -Ok ($task.artifacts[0].name -eq 'plan.json') `
        -Detail "artifact=$($task.artifacts[0].name)"

    $approvals = 0
    $kinds = @()
    while ($null -ne $task.pending_confirmation -and $approvals -lt 5) {
        $kinds += $task.pending_confirmation.kind
        $confirmationId = $task.pending_confirmation.id
        $uri = "$base/$($task.task.id)/confirmations/$confirmationId"
        $task = Invoke-JsonApi -Method Post -Uri $uri -Body '{"decision":"approved"}'
        $approvals++
        Add-Step -Name "确认 $($kinds[-1])" `
            -Ok ($task.task.status -ne 'failed') `
            -Detail "status=$($task.task.status) artifacts=$($task.artifacts.Count)"
    }
    Add-Step -Name '任务完成' `
        -Ok ($task.task.status -eq 'completed') `
        -Detail "status=$($task.task.status) approvals=$approvals artifacts=$($task.artifacts.Count)"

    $timeline = Invoke-JsonApi -Uri "$base/$($task.task.id)/timeline"
    $eventTypes = @($timeline.events | ForEach-Object { $_.type })
    Add-Step -Name '事件时间线' `
        -Ok ($eventTypes[0] -eq 'task.created' -and $eventTypes[-1] -eq 'task.completed' -and $timeline.events[-1].seq -eq $timeline.events.Count) `
        -Detail "events=$($timeline.events.Count) last_seq=$($timeline.last_seq)"

    $recap = [ordered]@{
        ok      = (@($steps | Where-Object { -not $_.ok }).Count -eq 0)
        db      = $dbPath
        tools   = @($toolNames)
        documents = [ordered]@{
            uploaded  = if ($null -ne $upload) { $upload.ok } else { $false }
            artifacts = if ($null -ne $upload) { @($upload.artifacts) } else { @() }
            rule_pack = if ($null -ne $upload) { $upload.rule_pack } else { $null }
            audit     = if ($null -ne $upload) {
                [ordered]@{
                    counts   = $upload.audit_counts
                    findings = $upload.findings
                    checksum = $upload.audit_checksum
                }
            } else { $null }
        }
        model   = [ordered]@{
            provider       = $modelInfo.provider
            external       = $modelInfo.external
            configured     = $modelInfo.configured
            allow_external = $modelInfo.allow_external
        }
        agent   = [ordered]@{
            task_id   = $task.task.id
            status    = $task.task.status
            approvals = $approvals
            artifacts = @($task.artifacts | ForEach-Object { $_.name })
            events    = $timeline.events.Count
        }
        steps   = @($steps)
        health  = $health
    }
} finally {
    if ($process -and -not $process.HasExited) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
    if (-not $recap) {
        $recap = [ordered]@{ ok = $false; db = $dbPath; steps = @($steps) }
    }
    Pop-Location
}

Write-Host ""
$recap | ConvertTo-Json -Depth 8
if (-not $recap.ok) { exit 1 }
exit 0
