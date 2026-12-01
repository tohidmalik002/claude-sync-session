"""Windows pieces: the background task, notifications, restarting the Claude app.

Every PowerShell call passes text through environment variables, never by
pasting it into the script, so titles with quotes can't break or inject.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TASK_PATH = "\\session-sync\\"
TASK_NAME = "pull"
APP_ID = "Claude_pzs8sxrjxfjjc!Claude"
NO_WINDOW = 0x08000000

LAUNCHER = '''"""session-sync background launcher (written by setup; safe to delete with /sync-session uninstall).
Finds the installed plugin each run, so plugin updates never break the scheduled task."""
import json, pathlib, subprocess, sys
home = pathlib.Path(__file__).resolve().parent
cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
roots = [cfg.get("plugin_root") or ""]
roots += sorted((str(p) for p in (pathlib.Path.home() / ".claude" / "plugins" / "cache").glob("*/session-sync/*")), reverse=True)
python = sys.executable.replace("pythonw.exe", "python.exe")
for root in roots:
    script = pathlib.Path(root) / "core" / "claude_sync.py"
    if root and script.exists():
        log = open(home / "logs" / "sync.log", "a", encoding="utf-8")
        subprocess.run([python, str(script), "background"], stdout=log, stderr=log, creationflags=0x08000000,
                       env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
        break
'''


def _ps(script: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                          env={**os.environ, **(env or {})})


# ---------------------------------------------------------------- background task

def install_task(sync_home: Path) -> str:
    (sync_home / "logs").mkdir(parents=True, exist_ok=True)
    launcher = sync_home / "run.py"
    launcher.write_text(LAUNCHER, encoding="utf-8")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else Path(sys.executable))
    r = _ps(
        "$a = New-ScheduledTaskAction -Execute $env:SS_EXE -Argument ('\"' + $env:SS_RUN + '\"');"
        "$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;"
        "$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 2);"
        "$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)"
        " -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries;"
        "Register-ScheduledTask -TaskPath $env:SS_PATH -TaskName $env:SS_NAME -Action $a -Trigger $t1,$t2"
        " -Settings $s -Force | Out-Null; 'ok'",
        {"SS_EXE": exe, "SS_RUN": str(launcher), "SS_PATH": TASK_PATH, "SS_NAME": TASK_NAME})
    if "ok" not in r.stdout:
        raise RuntimeError(f"couldn't create the background task: {r.stderr.strip()[:300]}")
    return "Background sync on (at login + every 2 minutes)."


def remove_task() -> None:
    _ps("Unregister-ScheduledTask -TaskPath $env:SS_PATH -TaskName $env:SS_NAME -Confirm:$false -ErrorAction SilentlyContinue",
        {"SS_PATH": TASK_PATH, "SS_NAME": TASK_NAME})


def task_status() -> str:
    r = _ps("$i = Get-ScheduledTaskInfo -TaskPath $env:SS_PATH -TaskName $env:SS_NAME -ErrorAction SilentlyContinue;"
            "$t = Get-ScheduledTask -TaskPath $env:SS_PATH -TaskName $env:SS_NAME -ErrorAction SilentlyContinue;"
            "if ($t) { $t.State.ToString() + '|' + $i.LastRunTime.ToString('yyyy-MM-dd HH:mm') + '|' + $i.LastTaskResult }",
            {"SS_PATH": TASK_PATH, "SS_NAME": TASK_NAME})
    out = r.stdout.strip()
    if not out:
        return "Background sync: off."
    state, last, code = (out.split("|") + ["", ""])[:3]
    return f"Background sync: {state.lower()}, last run {last} (result {code})."


# ---------------------------------------------------------------- notifications

def toast(title: str, body: str) -> None:
    """A Windows notification, shown even while the Claude app is closed."""
    _ps("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$n = $x.GetElementsByTagName('text');"
        "$n.Item(0).AppendChild($x.CreateTextNode($env:SS_TITLE)) | Out-Null;"
        "$n.Item(1).AppendChild($x.CreateTextNode($env:SS_BODY)) | Out-Null;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($x))",
        {"SS_TITLE": title[:120], "SS_BODY": body[:400]}, timeout=30)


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
