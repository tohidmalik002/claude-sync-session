"""Windows pieces: restarting the Claude app, and removing the old background task.

Every PowerShell call passes text through environment variables, never by
pasting it into the script, so titles with quotes can't break or inject.
"""
from __future__ import annotations

import os
import subprocess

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

RESTART = (
    "Start-Sleep -Seconds 4;"
    "$p = Get-Process -Name claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*WindowsApps*' };"
    "$p | ForEach-Object { [void]$_.CloseMainWindow() };"
    "Start-Sleep -Seconds 6;"
    "Get-Process -Name claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*WindowsApps*' } | Stop-Process -Force;"
    "Start-Sleep -Seconds 2;"
    "Start-Process ('shell:AppsFolder\\' + $env:SS_APP)"
)


def restart_claude() -> str:
    """Quit and reopen the Claude app from a helper outside the app, so it survives the quit."""
    script = RESTART.replace("$env:SS_APP", f"'{APP_ID}'")
    cmd = f'powershell -NoProfile -WindowStyle Hidden -Command "{script}"'
    r = _ps("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:SS_CMD};"
            "$r.ReturnValue", {"SS_CMD": cmd})
    if r.stdout.strip() != "0":
        raise RuntimeError(f"couldn't start the restart helper: {(r.stderr or r.stdout).strip()[:200]}")
    return "Claude will quit and reopen in a few seconds."
