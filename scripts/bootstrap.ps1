<#
.SYNOPSIS
    一次性准备本地开发环境：Python 3.12 虚拟环境、后端依赖、前端依赖。

.EXAMPLE
    pwsh -File scripts/bootstrap.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$SkipWeb
)

. "$PSScriptRoot/common.ps1"

$root = Enter-Repo
try {
    Write-Step "定位 Python 3.12"
    $interpreter = Find-Python312 -Explicit $Python
    Write-Host "使用解释器: $($interpreter.Exe) $($interpreter.Args -join ' ')"

    $venvPython = Get-VenvPython
    if (-not $venvPython) {
        Write-Step "创建 .venv"
        & $interpreter.Exe @($interpreter.Args) -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败" }
        $venvPython = Get-VenvPython
    } else {
        Write-Step "复用已有 .venv"
    }

    Write-Step "安装后端依赖（含 dev 工具）"
    & $venvPython -m pip install --upgrade pip --quiet
    & $venvPython -m pip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) { throw "后端依赖安装失败" }

    if (-not $SkipWeb) {
        $pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
        if (-not $pnpm) {
            throw "未找到 pnpm：执行 corepack enable 或 npm i -g pnpm 后重试（或用 -SkipWeb 跳过前端）"
        }
        Write-Step "安装前端依赖"
        & pnpm install
        if ($LASTEXITCODE -ne 0) { throw "前端依赖安装失败" }
    }

    Write-Step "迁移当前数据库"
    $code = Invoke-RepoPython -Arguments @('-m', 'alembic', '-c', 'apps/api/alembic.ini', 'upgrade', 'head')
    if ($code -ne 0) { throw "数据库迁移失败（检查 TSW_DATABASE_URL）" }

    Write-Host ""
    Write-Host "环境就绪。下一步：" -ForegroundColor Green
    Write-Host "  pwsh -File scripts/dev.ps1      # 启动 API + Web"
    Write-Host "  pwsh -File scripts/test.ps1     # 全部质量门禁"
    Write-Host "  pwsh -File scripts/smoke.ps1    # 离线冒烟演示"
} finally {
    Pop-Location
}
