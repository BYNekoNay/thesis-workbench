<#
.SYNOPSIS
    启动本地开发环境：先迁移数据库，再跑 API；默认同时起 Web。

.EXAMPLE
    pwsh -File scripts/dev.ps1
    pwsh -File scripts/dev.ps1 -NoWeb -NoReload
#>
[CmdletBinding()]
param(
    [switch]$NoWeb,
    [switch]$NoReload,
    [switch]$SkipMigrate
)

. "$PSScriptRoot/common.ps1"

$root = Enter-Repo
$webProcess = $null
try {
    if (-not $SkipMigrate) {
        Write-Step "迁移数据库到 head"
        $code = Invoke-RepoPython -Arguments @('-m', 'alembic', '-c', 'apps/api/alembic.ini', 'upgrade', 'head')
        if ($code -ne 0) { throw "迁移失败：查看上面的输出，或检查 TSW_DATABASE_URL" }
    }

    if (-not $NoWeb) {
        Write-Step "启动 Web（http://127.0.0.1:3000）"
        $webProcess = Start-PnpmProcess -Arguments @('dev') -WorkingDirectory $root
    }

    $host_address = if ($env:TSW_API_HOST) { $env:TSW_API_HOST } else { '127.0.0.1' }
    $port = if ($env:TSW_API_PORT) { $env:TSW_API_PORT } else { '8000' }

    Write-Step "启动 API（http://${host_address}:${port}，文档 /docs）"
    $arguments = @('-m', 'uvicorn', 'app.main:app', '--host', $host_address, '--port', $port)
    if (-not $NoReload) { $arguments += '--reload' }
    $code = Invoke-RepoPython -Arguments $arguments
    if ($code -ne 0) { throw "API 退出码 $code" }
} finally {
    if ($webProcess -and -not $webProcess.HasExited) {
        Write-Step "停止 Web"
        # pnpm/Next 会派生子进程；只杀包装进程会留下孤儿 node 占用 3000 端口。
        try {
            & taskkill.exe /PID $webProcess.Id /T /F 2>$null | Out-Null
        } catch {
            Write-Warning "taskkill 失败，退回 Stop-Process：$($_.Exception.Message)"
        }
        Stop-Process -Id $webProcess.Id -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
