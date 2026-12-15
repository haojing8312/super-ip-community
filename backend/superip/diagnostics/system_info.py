"""Read-only system summaries. No model imports, networking or dump collection."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import platform
import re
import subprocess


def speech_versions(root):
    from itertools import islice
    from .safe_io import safe_path
    from .projection import version
    site = Path(root) / 'venv/Lib/site-packages'
    packages = []
    if not safe_path(root, site) or not site.is_dir():
        return packages
    try:
        for item in islice(site.iterdir(), 512):
            match = re.fullmatch(r'(faster_whisper|ctranslate2|onnxruntime|torch|funasr|kaldi_native_fbank|av)-(.+)\.dist-info', item.name)
            if match and version(match[2]) and safe_path(root, item):
                packages.append({'name': match[1], 'version': match[2]})
    except OSError:
        pass
    return packages


def environment():
    result = {"system": platform.system(), "release": platform.release(), "os_version": platform.version(),
              "architecture": platform.machine(), "python": platform.python_version(), "observed_now": True}
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0]
                if isinstance(cpu, str) and re.fullmatch(r"[A-Za-z0-9()@ .+_-]{1,160}", cpu):
                    result["cpu"] = cpu.strip()
            class Memory(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            *[(name, ctypes.c_ulonglong) for name in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]]
            memory = Memory()
            memory.length = ctypes.sizeof(memory)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                result["physical_memory_bytes"] = memory.total
        except (OSError, AttributeError):
            result["hardware_status"] = "unavailable"
    return result


def windows_crash(process, executable: Path):
    """A fixed query, exact executable+PID+time match; never include unrelated python crashes."""
    if os.name != "nt":
        return {"status": "unsupported"}, None
    from .projection import timestamp
    if not process or type(process.get("pid")) is not int or not timestamp(process.get("started_at")) or not timestamp(process.get("finished_at")):
        return {"status": "missing", "reason": "no_process_identity"}, None
    # Input arrives via stdin, never interpolated into executable PowerShell code.
    script = r'''
$ErrorActionPreference='Stop'
$q=[Console]::In.ReadToEnd()|ConvertFrom-Json
$start=([DateTimeOffset]::Parse($q.started_at)).UtcDateTime.AddSeconds(-2)
$end=([DateTimeOffset]::Parse($q.finished_at)).UtcDateTime.AddMinutes(2)
$items=@(Get-WinEvent -FilterHashtable @{LogName='Application';ProviderName='Application Error';Id=1000;StartTime=$start;EndTime=$end} -MaxEvents 40 -ErrorAction SilentlyContinue)
$out=@()
foreach($item in $items){
  $xml=[xml]$item.ToXml();$fields=@{}
  foreach($d in $xml.Event.EventData.Data){$fields[$d.Name]=[string]$d.'#text'}
  $pidText=$fields['ProcessId'];$pidValue=0L
  if($pidText -match '^0x'){$pidValue=[Convert]::ToInt64($pidText.Substring(2),16)}elseif($pidText -match '^\d+$'){$pidValue=[long]$pidText}
  if($pidValue -eq $q.pid -and $fields['AppPath'] -eq $q.executable){
    $out+=@{at=$item.TimeCreated.ToUniversalTime().ToString('o');module=$fields['ModuleName'];module_version=$fields['ModuleVersion'];exception_code=$fields['ExceptionCode'];offset=$fields['FaultingOffset']}
  }
}
ConvertTo-Json -InputObject @($out) -Compress
'''
    try:
        completed = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps({**process, "executable": str(executable)}), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode:
            return {"status": "unreadable"}, None
        rows = json.loads(completed.stdout or "[]")
        if not isinstance(rows, list):
            raise ValueError()
        projected = []
        for row in rows[:10]:
            if not isinstance(row, dict):
                continue
            out = {}
            for key, pattern in {"module": r"[A-Za-z0-9_.-]{1,100}\.(?:dll|exe|pyd)",
                                 "module_version": r"[0-9.]{1,40}", "exception_code": r"[0-9a-fA-Fx]{1,18}",
                                 "offset": r"[0-9a-fA-Fx]{1,18}"}.items():
                if isinstance(row.get(key), str) and re.fullmatch(pattern, row[key]):
                    out[key] = row[key]
            if timestamp(row.get("at")):
                out["at"] = row["at"]
            projected.append(out)
        return {"status": "collected" if projected else "missing", "reason": "matched" if projected else "no_matching_event"}, projected
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}, None
    except (OSError, ValueError):
        return {"status": "unreadable"}, None
