# 由 scripts/*.ps1 点源引用，不单独执行。
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# 统一 UTF-8：Windows PowerShell 5.1 默认按 ANSI 解码子进程输出，
# 中文会变成 “æœªæ‰¾åˆ° soffice” 这种乱码。
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
    # 某些重定向环境下没有控制台句柄，忽略即可。
}
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

function Get-RepoRoot {
    return (Split-Path -Parent $PSScriptRoot)
}

function Get-VenvPython {
    $candidate = Join-Path (Get-RepoRoot) '.venv\Scripts\python.exe'
    if (Test-Path $candidate) { return $candidate }
    return $null
}

function Test-PythonVersion {
    param(
        [Parameter(Mandatory)] [string]$Exe,
        [string[]]$PrefixArgs = @(),
        [int]$MinMajor = 3,
        [int]$MinMinor = 12
    )
    if (-not (Test-Path $Exe)) { return $false }
    try {
        $output = & $Exe @PrefixArgs -c "import sys; print(int(sys.version_info[:2] >= ($MinMajor, $MinMinor)))" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$output".Trim() -eq '1')
    } catch {
        return $false
    }
}

function Find-Python312 {
    param([string]$Explicit)

    $candidates = [System.Collections.Generic.List[object]]::new()
    if ($Explicit) {
        $candidates.Add([pscustomobject]@{ Exe = $Explicit; Args = @() })
    }

    # uv 管理的解释器通常比系统装的最新、最干净。
    $uvRoot = Join-Path $env:APPDATA 'uv\python'
    if (Test-Path $uvRoot) {
        Get-ChildItem $uvRoot -Directory -Filter 'cpython-3.1*' -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object {
                $candidates.Add([pscustomobject]@{
                        Exe  = (Join-Path $_.FullName 'python.exe')
                        Args = @()
                    })
            }
    }

    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $candidates.Add([pscustomobject]@{ Exe = $launcher.Source; Args = @('-3') })
    }
    foreach ($name in @('python3.13', 'python3.12', 'python3', 'python')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) {
            $candidates.Add([pscustomobject]@{ Exe = $command.Source; Args = @() })
        }
    }

    foreach ($candidate in $candidates) {
        if (Test-PythonVersion -Exe $candidate.Exe -PrefixArgs $candidate.Args) {
            return $candidate
        }
    }

    throw @"
未找到可用的 Python 3.12+。
安装方式任选其一，然后重跑本脚本：
  - winget install Python.Python.3.12
  - 或安装 uv 后执行: uv python install 3.12
  - 或显式指定: pwsh -File scripts/bootstrap.ps1 -Python 'C:\path\to\python.exe'
"@
}

function Invoke-RepoPython {
    param([Parameter(Mandatory)] [string[]]$Arguments)

    $venv = Get-VenvPython
    if (-not $venv) {
        throw "缺少 .venv：先运行 pwsh -File scripts/bootstrap.ps1"
    }
    $root = Get-RepoRoot
    $env:PYTHONPATH = "$root\apps\api;$root"
    & $venv @Arguments
    return $LASTEXITCODE
}

function Enter-Repo {
    $root = Get-RepoRoot
    Push-Location $root
    $env:PYTHONPATH = "$root\apps\api;$root"
    return $root
}

function Get-PnpmExecutable {
    <#
        Get-Command pnpm 在 Windows 上通常解析到 pnpm.ps1，而 Start-Process
        不能直接执行 .ps1（报 “不是有效的 Win32 应用程序”）。优先找 .cmd 垫片。
    #>
    $commands = Get-Command pnpm -All -ErrorAction SilentlyContinue
    foreach ($command in $commands) {
        if ($command.Source -like '*.cmd' -or $command.Source -like '*.exe') {
            return $command.Source
        }
    }
    foreach ($command in $commands) {
        if ($command.Source -like '*.ps1') {
            return $command.Source
        }
    }
    return $null
}

function Start-PnpmProcess {
    param(
        [Parameter(Mandatory)] [string[]]$Arguments,
        [Parameter(Mandatory)] [string]$WorkingDirectory
    )

    $executable = Get-PnpmExecutable
    if (-not $executable) { throw "未找到 pnpm：执行 corepack enable 或 npm i -g pnpm" }

    if ($executable -like '*.ps1') {
        return Start-Process -FilePath 'powershell' `
            -ArgumentList (@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $executable) + $Arguments) `
            -WorkingDirectory $WorkingDirectory -PassThru -NoNewWindow
    }
    return Start-Process -FilePath $executable -ArgumentList $Arguments `
        -WorkingDirectory $WorkingDirectory -PassThru -NoNewWindow
}

function Write-Step {
    param([Parameter(Mandatory)] [string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Invoke-JsonApi {
    <#
        调用 JSON 接口并按 UTF-8 解码。

        Windows PowerShell 5.1 的 Invoke-RestMethod 不理会 Content-Type 里的
        charset，会把 UTF-8 当成 Latin-1，中文全变乱码；这里显式取字节流解码。
        发送时同样用 UTF-8 字节，避免中文请求体被按 ANSI 编码发出。
    #>
    param(
        [Parameter(Mandatory)] [string]$Uri,
        [string]$Method = 'GET',
        [string]$Body,
        [int]$TimeoutSec = 5
    )

    $parameters = @{
        Uri            = $Uri
        Method         = $Method
        UseBasicParsing = $true
        TimeoutSec     = $TimeoutSec
    }
    if ($PSBoundParameters.ContainsKey('Body') -and $Body) {
        $parameters['Body'] = [System.Text.Encoding]::UTF8.GetBytes($Body)
        $parameters['ContentType'] = 'application/json; charset=utf-8'
    }

    $response = Invoke-WebRequest @parameters
    $bytes = $response.RawContentStream.ToArray()
    $text = [System.Text.Encoding]::UTF8.GetString($bytes)
    return ($text | ConvertFrom-Json)
}
