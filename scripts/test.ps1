<#
.SYNOPSIS
    全部质量门禁：pytest / ruff / pyright / 前端 typecheck / biome。

.EXAMPLE
    pwsh -File scripts/test.ps1
    pwsh -File scripts/test.ps1 -SkipWeb
#>
[CmdletBinding()]
param(
    [switch]$SkipWeb,
    [switch]$WithCoverage
)

. "$PSScriptRoot/common.ps1"

$root = Enter-Repo
$failures = [System.Collections.Generic.List[string]]::new()

function Invoke-Gate {
    param(
        [Parameter(Mandatory)] [string]$Name,
        [Parameter(Mandatory)] [scriptblock]$Body
    )
    Write-Step $Name
    & $Body
    if ($LASTEXITCODE -ne 0) {
        $failures.Add($Name)
        Write-Host "[失败] $Name（退出码 $LASTEXITCODE）" -ForegroundColor Red
    }
}

try {
    $pytestArgs = @('-m', 'pytest', '-q')
    if ($WithCoverage) {
        $pytestArgs = @('-m', 'pytest', '-q', '--cov=apps/api/app', '--cov-report=term-missing')
    }
    Invoke-Gate -Name 'pytest' -Body { Invoke-RepoPython -Arguments $pytestArgs }
    Invoke-Gate -Name 'ruff check' -Body { Invoke-RepoPython -Arguments @('-m', 'ruff', 'check', '.') }
    Invoke-Gate -Name 'ruff format' -Body { Invoke-RepoPython -Arguments @('-m', 'ruff', 'format', '--check', '.') }
    Invoke-Gate -Name 'pyright' -Body { Invoke-RepoPython -Arguments @('-m', 'pyright') }

    if (-not $SkipWeb) {
        $pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
        if (-not $pnpm) {
            $failures.Add('pnpm（未安装）')
        } else {
            Invoke-Gate -Name 'web typecheck' -Body { & pnpm typecheck }
            Invoke-Gate -Name 'web lint' -Body { & pnpm lint }
            Invoke-Gate -Name 'web test' -Body { & pnpm --filter @tsw/web test }
        }
    }
} finally {
    Pop-Location
}

$recap = [ordered]@{
    ok       = ($failures.Count -eq 0)
    failed   = @($failures)
    skip_web = [bool]$SkipWeb
}
$recap | ConvertTo-Json -Compress

if ($failures.Count -gt 0) {
    Write-Host ""
    Write-Host "质量门禁未通过：$($failures -join '；')" -ForegroundColor Red
    exit 1
}
Write-Host ""
Write-Host "质量门禁全部通过。" -ForegroundColor Green
exit 0
