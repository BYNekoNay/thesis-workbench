"""可选目录域实算刷新。

XML 层由 ``docx_engine.patches`` 写入 ``w:updateFields`` 与 TOC/PAGEREF/REF 的
``w:fldChar`` 脏标记；本模块在 Windows 上优先尝试 Word COM（pywin32 或
PowerShell），失败时再尝试 LibreOffice，均不可用或校验失败则静默降级为
``dirty_flag_only``。任何尝试都在同目录候选副本上进行，并在替换前核对媒体与
文本框/图形/公式等关键对象未丢失，绝不阻断主落盘流程。
"""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_FIELD_INSTR_RE = re.compile(r"^\s*(?:TOC|PAGEREF|REF)\b", re.IGNORECASE)
_INSTR_TEXT_RE = re.compile(r"<w:instrText\b[^>]*>(.*?)</w:instrText>", re.DOTALL)
_FLD_SIMPLE_RE = re.compile(r'<w:fldSimple\b[^>]*\bw:instr="([^"]*)"')

_WIN32COM_SCRIPT = r"""
import sys

try:
    import win32com.client
except Exception as exc:
    print(f"pywin32_unavailable:{exc}", file=sys.stderr)
    sys.exit(2)

path = sys.argv[1]
word = None
doc = None
failed = False
try:
    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    doc = word.Documents.Open(path, False, False)
    for toc in doc.TablesOfContents:
        toc.Update()
    doc.Fields.Update()
    doc.Save()
except Exception as exc:
    failed = True
    print(f"word_com_failed:{exc}", file=sys.stderr)
finally:
    if doc is not None:
        try:
            doc.Close(False)
        except Exception:
            pass
    if word is not None:
        try:
            word.Quit()
        except Exception:
            pass
if failed:
    sys.exit(1)
print("WORD_COM_OK")
"""

_WORD_POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$path = $env:TSW_TOC_DOCX_PATH
$word = $null
$doc = $null
$failed = $false
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $doc = $word.Documents.Open($path, $false, $false)
    foreach ($toc in $doc.TablesOfContents) { $toc.Update() }
    $doc.Fields.Update()
    $doc.Save()
} catch {
    $failed = $true
    Write-Error $_
} finally {
    if ($doc -ne $null) { try { $doc.Close($false) } catch {} }
    if ($word -ne $null) { try { $word.Quit() } catch {} }
    if ($doc -ne $null) {
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($doc) } catch {}
    }
    if ($word -ne $null) {
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($word) } catch {}
    }
}
if ($failed) { exit 1 }
[Console]::Out.WriteLine('WORD_COM_OK')
exit 0
"""


@dataclass(frozen=True, slots=True)
class TocRefreshResult:
    refreshed: bool
    method: str
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "toc_refreshed": self.refreshed,
            "toc_refresh_method": self.method,
        }


def has_refreshable_fields(path: Path) -> bool:
    """快速判断文档是否含 TOC / PAGEREF / REF 域指令。"""
    try:
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False
    for match in _INSTR_TEXT_RE.finditer(xml):
        instruction = html.unescape(re.sub(r"<[^>]+>", "", match.group(1)))
        if _FIELD_INSTR_RE.search(instruction):
            return True
    for match in _FLD_SIMPLE_RE.finditer(xml):
        instruction = html.unescape(match.group(1))
        if _FIELD_INSTR_RE.search(instruction):
            return True
    return False


def _object_snapshot(path: Path) -> tuple[dict[str, int], dict[str, str], str]:
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise zipfile.BadZipFile("zip crc check failed")
        xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
        counts = {
            "txbx": xml.count("txbxContent"),
            "drawing": xml.count("<w:drawing"),
            "pict": xml.count("<w:pict"),
            "object": xml.count("<w:object"),
            "omml": xml.count("<w:oMath"),
        }
        txbx_blocks = re.findall(r"<w:txbxContent\b.*?</w:txbxContent>", xml, re.DOTALL)
        txbx_texts = [html.unescape(re.sub(r"<[^>]+>", "", block)) for block in txbx_blocks]
        txbx_digest = hashlib.sha256("\x1f".join(txbx_texts).encode("utf-8")).hexdigest()
        media: dict[str, str] = {}
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith("word/media/"):
                continue
            media[info.filename] = hashlib.sha256(archive.read(info.filename)).hexdigest()
        return counts, media, txbx_digest


def _validate_refreshed(original: Path, candidate: Path) -> bool:
    try:
        before_counts, before_media, before_txbx = _object_snapshot(original)
        after_counts, after_media, after_txbx = _object_snapshot(candidate)
    except (OSError, KeyError, zipfile.BadZipFile):
        return False
    if any(after_counts[key] < before_counts[key] for key in before_counts):
        return False
    if before_txbx != after_txbx:
        return False
    return all(after_media.get(name) == digest for name, digest in before_media.items())


def _run_process(
    argv: list[str],
    *,
    timeout_s: float,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _try_word_com(path: Path, timeout_s: float) -> str | None:
    """尝试 Word COM；成功返回 None，失败返回简短错误原因。"""
    if sys.platform != "win32":
        return "not_windows"
    errors: list[str] = []
    try:
        python_script = (
            "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('win32com') else 3)"
        )
        probe = _run_process(
            [sys.executable, "-c", python_script],
            timeout_s=10.0,
        )
        if probe is not None and probe.returncode == 0:
            proc = _run_process(
                [sys.executable, "-c", _WIN32COM_SCRIPT, str(path.resolve())],
                timeout_s=timeout_s,
            )
            if proc is not None and proc.returncode == 0 and "WORD_COM_OK" in proc.stdout:
                return None
            detail = (
                proc.stderr or proc.stdout or "win32com_timeout"
                if proc is not None
                else "win32com_timeout"
            )
            errors.append(f"pywin32:{detail.strip()[:160]}")
        else:
            errors.append("pywin32:unavailable")
    except OSError as exc:
        errors.append(f"pywin32:{exc}")

    shell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if shell is None:
        errors.append("powershell:unavailable")
        return "; ".join(errors)
    env = os.environ.copy()
    env["TSW_TOC_DOCX_PATH"] = str(path.resolve())
    proc = _run_process(
        [shell, "-NoProfile", "-NonInteractive", "-Command", _WORD_POWERSHELL_SCRIPT],
        timeout_s=timeout_s,
        env=env,
    )
    if proc is not None and proc.returncode == 0 and "WORD_COM_OK" in proc.stdout:
        return None
    detail = (
        proc.stderr or proc.stdout or "powershell_timeout"
        if proc is not None
        else "powershell_timeout"
    )
    errors.append(f"powershell:{detail.strip()[:160]}")
    return "; ".join(errors)


def _try_libreoffice(path: Path, timeout_s: float) -> str | None:
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if binary is None:
        return "libreoffice_unavailable"
    out_dir = path.parent / f".{path.stem}.lo-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = _run_process(
            [
                binary,
                "--headless",
                "--norestore",
                "--convert-to",
                "docx",
                "--outdir",
                str(out_dir),
                str(path.resolve()),
            ],
            timeout_s=timeout_s,
        )
        if proc is None:
            return "libreoffice_timeout"
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"returncode={proc.returncode}").strip()
            return detail[:200]
        converted = out_dir / path.name
        if not converted.exists() or converted.stat().st_size == 0:
            return "libreoffice_output_missing"
        path.write_bytes(converted.read_bytes())
        return None
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def refresh_toc_fields(path: Path, *, timeout_s: float = 60.0) -> TocRefreshResult:
    """尝试实算刷新目录/域；任何失败均静默降级为仅保留 XML 脏标记。"""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        return TocRefreshResult(False, "dirty_flag_only", "file_missing")
    if not has_refreshable_fields(path):
        return TocRefreshResult(False, "dirty_flag_only", "no_refreshable_fields")

    original_bytes = path.read_bytes()
    candidate = path.with_name(f".{path.name}.toc-refresh.tmp.docx")
    errors: list[str] = []
    try:
        candidate.write_bytes(original_bytes)
        word_error = _try_word_com(candidate, timeout_s)
        if word_error is None and _validate_refreshed(path, candidate):
            os.replace(candidate, path)
            return TocRefreshResult(True, "word_com", None)
        errors.append(f"word_com:{word_error or 'object_integrity_failed'}")

        candidate.write_bytes(original_bytes)
        lo_error = _try_libreoffice(candidate, timeout_s)
        if lo_error is None and _validate_refreshed(path, candidate):
            os.replace(candidate, path)
            return TocRefreshResult(True, "libreoffice", None)
        errors.append(f"libreoffice:{lo_error or 'object_integrity_failed'}")
        return TocRefreshResult(False, "dirty_flag_only", "; ".join(errors)[:500])
    except OSError as exc:
        return TocRefreshResult(False, "dirty_flag_only", f"refresh_io_error:{exc}")
    finally:
        candidate.unlink(missing_ok=True)


__all__ = [
    "TocRefreshResult",
    "has_refreshable_fields",
    "refresh_toc_fields",
]
