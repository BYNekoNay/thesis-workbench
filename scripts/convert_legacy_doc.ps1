<#
.SYNOPSIS
    把 Word 97-2003 的 .doc 批量另存为 .docx（只读打开，原文件不动）。

.DESCRIPTION
    使用本机已安装的 Word（COM 自动化）。本机没有 LibreOffice 时这是唯一的转换路径。
    输出目录独立于输入目录；每处理完一个文件就更新 manifest，Word 中途崩溃也不会丢结果。
    Word 不存在或 COM 不可用时整体返回 word_unavailable，调用方必须显式报错。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/convert_legacy_doc.ps1 `
        -InputDir "G:\毕业论文" -OutputDir "var\batch\inputs" -ManifestPath "var\batch\convert.json"
#>
param(
    [Parameter(Mandatory)] [string]$InputDir,
    [Parameter(Mandatory)] [string]$OutputDir,
    [Parameter(Mandatory)] [string]$ManifestPath,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
# Word 会用"当前工作目录"解析相对路径，必须统一成绝对路径，否则 SaveAs 会失败。
$InputDir = [System.IO.Path]::GetFullPath($InputDir)
$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
$ManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
    # 没有控制台句柄时忽略编码设置
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$manifestDir = Split-Path -Parent $ManifestPath
if ($manifestDir) {
    New-Item -ItemType Directory -Force -Path $manifestDir | Out-Null
}

$records = @()
$failed = 0
$state = 'running'

function Save-Manifest {
    param([string]$Status, [string]$ErrorMessage)
    $payload = [pscustomobject]@{
        status = $Status
        error  = $ErrorMessage
        files  = @($records)
    }
    $json = $payload | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText(
        $ManifestPath,
        $json,
        (New-Object System.Text.UTF8Encoding($false))
    )
}

function Start-Word {
    $application = New-Object -ComObject Word.Application
    $application.Visible = $false
    $application.DisplayAlerts = 0
    return $application
}

function Stop-Word {
    param($Application)
    if ($null -eq $Application) { return }
    try { $Application.Quit() } catch { }
    try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($Application) | Out-Null } catch { }
}

$word = $null
try {
    $word = Start-Word
} catch {
    $state = 'word_unavailable'
    Save-Manifest -Status $state -ErrorMessage $_.Exception.Message
    exit 2
}
Stop-Word -Application $word
$word = $null

Save-Manifest -Status $state -ErrorMessage $null

try {
    # Windows 的 -Filter '*.doc' 会同时匹配 .docx（8.3 短名语义），必须按扩展名精确过滤。
    $docs = @(Get-ChildItem -Path $InputDir -File | Where-Object { $_.Extension -eq '.doc' })
    foreach ($item in $docs) {
        $source = $item.FullName
        $target = Join-Path $OutputDir ($item.BaseName + '.docx')

        if ((-not $Force) -and (Test-Path -LiteralPath $target)) {
            $records += [pscustomobject]@{
                source = $source
                target = $target
                status = 'skipped'
                error  = $null
            }
            Save-Manifest -Status $state -ErrorMessage $null
            continue
        }

        # 每个文件单独一个 Word 实例：Word 2007 跨文件复用会偶发 0x800A01A8，
        # 隔离后单个文件崩溃不影响其它文件。
        $word = $null
        $doc = $null
        try {
            $word = Start-Word
            $doc = $word.Documents.Open($source, $false, $true)
            # Word 2007 支持 12（wdFormatXMLDocument）；16 只在 2010+ 可用。
            $doc.SaveAs($target, 12)
            $records += [pscustomobject]@{
                source = $source
                target = $target
                status = 'ok'
                error  = $null
            }
        } catch {
            $failed += 1
            $records += [pscustomobject]@{
                source = $source
                target = $target
                status = 'failed'
                error  = $_.Exception.Message
            }
        } finally {
            if ($null -ne $doc) {
                try { $doc.Close(0) } catch { }
            }
            Stop-Word -Application $word
            $word = $null
        }
        Save-Manifest -Status $state -ErrorMessage $null
    }
} finally {
    Stop-Word -Application $word
}

if ($failed -gt 0) {
    $state = 'partial'
    Save-Manifest -Status $state -ErrorMessage "$failed 个文件转换失败"
    exit 1
}
$state = 'ok'
Save-Manifest -Status $state -ErrorMessage $null
exit 0
