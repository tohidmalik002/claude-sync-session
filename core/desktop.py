"""Windows pieces: restarting the Claude app, and removing the old background task.

Every PowerShell call passes text through environment variables, never by
pasting it into the script, so titles with quotes can't break or inject.
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
from pathlib import Path

TASK_PATH = "\\session-sync\\"
TASK_NAME = "pull"
APP_ID = "Claude_pzs8sxrjxfjjc!Claude"
NO_WINDOW = 0x08000000


def _ps(script: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                          env={**os.environ, **(env or {})})


# ---------------------------------------------------------------- old background task

# Versions before 0.1.6 could add a scheduled task that synced every 2 minutes. It was
# removed (it raced the after-reply sync); this takes it off PCs that still have it.

def remove_task() -> None:
    """Remove the old scheduled task, if this PC has it (nothing happens otherwise)."""
    if os.name != "nt":
        return
    _ps("Unregister-ScheduledTask -TaskPath $env:SS_PATH -TaskName $env:SS_NAME -Confirm:$false -ErrorAction SilentlyContinue",
        {"SS_PATH": TASK_PATH, "SS_NAME": TASK_NAME})



# ---------------------------------------------------------------- restart the app

def _quoted(text) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def find_window(profile: Path | None) -> str:
    """PowerShell defining Find-Window: the app process of one profile, or of the Claude app
    opened directly (None). Other profiles' windows never match."""
    if profile:
        pattern = '--user-data-dir="?' + re.escape(str(profile)) + r'\\?("|\s|$)'
        test = f"$_.CommandLine -match {_quoted(pattern)}"
    else:
        test = "$_.CommandLine -notmatch '--user-data-dir='"
    return ("function Find-Window { Get-CimInstance Win32_Process -Filter \"Name='claude.exe'\" | Where-Object { "
            "$_.ExecutablePath -like '*WindowsApps*' -and $_.CommandLine -and $_.CommandLine -notmatch '--type=' "
            f"-and {test} }} }}; ")


def restart_script(profile: Path | None) -> str:
    if profile:  # the same arguments Multi Claude Desktop starts a profile with
        alias = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "claude-desktop.exe"
        arguments = f'"--user-data-dir={profile}" --claude-first-party-sign-in --restarted-by-app'
        start = f"Start-Process -FilePath {_quoted(alias)} -ArgumentList {_quoted(arguments)}"
    else:
        start = f"Start-Process {_quoted('shell:AppsFolder' + chr(92) + APP_ID)}"
    return (find_window(profile) +
            "Start-Sleep -Seconds 4; "
            "Find-Window | ForEach-Object { $p = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue; "
            "if ($p) { [void]$p.CloseMainWindow() } }; "
            "Start-Sleep -Seconds 6; "
            "Find-Window | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
            "Start-Sleep -Seconds 2; " + start)


def restart_claude(profile: Path | None = None) -> str:
    """Quit and reopen this Claude window from a helper outside the app, so it survives the quit.
    Windows of other profiles stay open."""
    encoded = base64.b64encode(restart_script(profile).encode("utf-16-le")).decode()
    cmd = f"powershell -NoProfile -WindowStyle Hidden -EncodedCommand {encoded}"
    r = _ps("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:SS_CMD};"
            "$r.ReturnValue", {"SS_CMD": cmd})
    if r.stdout.strip() != "0":
        raise RuntimeError(f"couldn't start the restart helper: {(r.stderr or r.stdout).strip()[:200]}")
    return "This Claude window will quit and reopen in a few seconds."
