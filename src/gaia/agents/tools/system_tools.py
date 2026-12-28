# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""SystemToolsMixin — read-only facts about this PC, the clipboard, and desktop notices.

Device discovery queries the configured model server. The other tools use the desktop.
"""

import platform

from gaia.agents.base.errors import exit_error
from gaia.agents.install_hints import missing_package_hint
from gaia.device import get_processor_name
from gaia.env import child_env
from gaia.llm.lemonade_client import resolve_lemonade_base_url
from gaia.logger import get_logger

logger = get_logger(__name__)

# ``notify_desktop``'s Windows fallback: the title and body reach PowerShell
# through the child's environment, never as text inside ``-Command``. A "'" in
# a model-supplied message would otherwise close the string literal and the
# rest of the message would run as PowerShell. ``$env:`` reads are values, not
# code, so ``NOTIFY_DESKTOP_PS_SCRIPT`` stays a constant no input can alter.
NOTIFY_TITLE_ENV_VAR = "GAIA_NOTIFY_TITLE"
NOTIFY_MESSAGE_ENV_VAR = "GAIA_NOTIFY_MESSAGE"
#: Seconds notify_desktop waits for PowerShell to fail before calling it shown.
NOTIFY_STARTUP_GRACE_S = 3

NOTIFY_DESKTOP_PS_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "[System.Windows.Forms.MessageBox]::Show("
    f"[string]$env:{NOTIFY_MESSAGE_ENV_VAR}, "
    f"[string]$env:{NOTIFY_TITLE_ENV_VAR})"
)


class SystemToolsMixin:
    """
    Mixin providing system and desktop tools.

    Tools provided:
    - get_system_info: OS, CPU, GPU/NPU, memory and disk
    - read_clipboard / write_clipboard: the system clipboard
    - notify_desktop: a desktop notification
    - list_windows: titles and processes of open windows
    """

    def register_system_tools(self) -> None:
        """Register the system and desktop tools into _TOOL_REGISTRY."""
        from gaia.agents.base.tools import tool

        @tool
        def get_system_info() -> dict:
            """Get information about the current system (OS, CPU, GPU/NPU, memory, disk).

            Answers "how much free disk space / memory do I have?" directly; no
            shell command is needed.

            Returns:
                Dictionary with os, cpu model, available GPU/NPU names, memory,
                disk, and python version info. Unknown devices are reported.
            """
            import sys

            info: dict = {
                "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
                "python": sys.version.split()[0],
                "gpu_devices": [],
                "npu_devices": [],
            }
            processor = get_processor_name()
            # Linux with no "model name" line (some ARM boards) still reports its family.
            if not processor and platform.system() == "Linux":
                processor = platform.processor()
            if processor:
                info["cpu_model"] = processor
            else:
                info["note"] = "CPU model could not be read."

            try:
                from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

                hardware = LemonadeClient(
                    base_url=resolve_lemonade_base_url(
                        getattr(self, "_base_url", None)
                    ),
                    verbose=False,
                ).get_system_info(timeout=(1, 2))
                devices = hardware.get("devices")
                if not isinstance(devices, dict):
                    info["note"] = (
                        info.get("note", "")
                        + " GPU/NPU devices were not reported by the model server."
                    ).strip()
                    devices = {}
                for key in (
                    "amd_igpu",
                    "amd_dgpu",
                    "amd_gpu",
                    "nvidia_gpu",
                    "metal",
                    "amd_npu",
                ):
                    entries = devices.get(key, [])
                    for device in entries if isinstance(entries, list) else [entries]:
                        if not isinstance(device, dict) or not device.get("available"):
                            continue
                        name = device.get("name")
                        if isinstance(name, str) and name:
                            kind = "npu_devices" if key == "amd_npu" else "gpu_devices"
                            if name not in info[kind]:
                                info[kind].append(name)
            except (LemonadeClientError, OSError, ValueError, KeyError) as exc:
                # Device discovery must not hide OS memory/disk results.
                logger.warning("Could not read GPU/NPU devices: %s", exc)
                info["note"] = (
                    info.get("note", "")
                    + " GPU/NPU devices could not be read (model server unavailable)."
                ).strip()
            try:
                import psutil

                mem = psutil.virtual_memory()
                disk = psutil.disk_usage("/")
                info["cpu_count"] = psutil.cpu_count(logical=True)
                info["cpu_percent"] = psutil.cpu_percent(interval=0.1)
                info["memory_total_gb"] = round(mem.total / 1e9, 1)
                info["memory_available_gb"] = round(mem.available / 1e9, 1)
                info["memory_used_pct"] = mem.percent
                info["disk_total_gb"] = round(disk.total / 1e9, 1)
                # Free is shared across an APFS container; macOS's "/" alone has
                # used only the system's few GB, so used/total reads nearly empty.
                info["disk_free_gb"] = round(disk.free / 1e9, 1)
                info["disk_used_pct"] = round(
                    (disk.total - disk.free) / disk.total * 100, 1
                )
            except ImportError:
                info["note"] = "psutil not installed. " + missing_package_hint("psutil")
            return {"status": "success", **info}

        @tool
        def read_clipboard() -> dict:
            """Read the current text content of the system clipboard.

            Returns:
                Dictionary with status and clipboard text content
            """
            try:
                import pyperclip

                text = pyperclip.paste()
                return {"status": "success", "content": text, "length": len(text)}
            except ImportError:
                return {
                    "status": "error",
                    "error": "pyperclip not installed. "
                    + missing_package_hint("pyperclip"),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool
        def write_clipboard(text: str) -> dict:
            """Write text to the system clipboard.

            Args:
                text: Text content to copy to clipboard

            Returns:
                Dictionary with status and confirmation
            """
            try:
                import pyperclip

                pyperclip.copy(text)
                return {
                    "status": "success",
                    "message": f"Copied {len(text)} characters to clipboard",
                }
            except ImportError:
                return {
                    "status": "error",
                    "error": "pyperclip not installed. "
                    + missing_package_hint("pyperclip"),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        @tool
        def notify_desktop(title: str, message: str, timeout: int = 5) -> dict:
            """Send a desktop notification to the user.

            Args:
                title: Notification title
                message: Notification body text
                timeout: How long to show the notification in seconds (default: 5)

            Returns:
                Dictionary with status and confirmation
            """
            try:
                from plyer import notification

                notification.notify(title=title, message=message, timeout=timeout)
                return {"status": "success", "message": f"Notification sent: {title}"}
            except ImportError:
                # Try Windows-native fallback via PowerShell toast
                if platform.system() == "Windows":
                    try:
                        import subprocess
                        import tempfile

                        with tempfile.TemporaryFile() as err:
                            proc = subprocess.Popen(
                                [
                                    "powershell",
                                    "-NoProfile",
                                    "-WindowStyle",
                                    "Hidden",
                                    "-Command",
                                    NOTIFY_DESKTOP_PS_SCRIPT,
                                ],
                                env=child_env(
                                    {
                                        NOTIFY_MESSAGE_ENV_VAR: message,
                                        NOTIFY_TITLE_ENV_VAR: title,
                                    }
                                ),
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=err,
                            )
                            # The box stays up until dismissed, so a process
                            # still alive here is the box showing; one that
                            # already exited non-zero never drew it.
                            try:
                                code = proc.wait(timeout=NOTIFY_STARTUP_GRACE_S)
                            except subprocess.TimeoutExpired:
                                code = 0
                            if code != 0:
                                err.seek(0)
                                return {
                                    "status": "error",
                                    "error": "Notification failed: "
                                    + exit_error("powershell", code, err.read()),
                                    "return_code": code,
                                }
                        return {
                            "status": "success",
                            "message": f"Notification sent via Windows fallback: {title}",
                        }
                    except Exception as e:
                        # Surface the REAL failure — the generic "plyer not
                        # installed" message below is only accurate when
                        # plyer truly isn't installed, not when this
                        # fallback itself errored for an unrelated reason.
                        logger.debug(
                            "Windows PowerShell notification fallback failed: %s", e
                        )
                        return {
                            "status": "error",
                            "error": f"Notification failed: {e}",
                        }
                return {
                    "status": "error",
                    "error": "plyer not installed. " + missing_package_hint("plyer"),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        # ── Phase 4: Computer Use (safe read-only subset) ────────────────────────
        # Phase 4d/4e (mouse/keyboard) OMITTED: require security guardrails not yet built.
        # Phase 4g (browser automation) covered by MCP integration.

        @tool
        def list_windows() -> dict:
            """List all open windows on the desktop with their titles and process names.

            Returns:
                Dictionary with status and list of windows (title, process, pid)
            """
            system = platform.system()
            windows = []

            if system == "Windows":
                try:
                    from pywinauto import Desktop

                    for win in Desktop(backend="uia").windows():
                        try:
                            windows.append(
                                {
                                    "title": win.window_text(),
                                    "process": win.process_id(),
                                    "visible": win.is_visible(),
                                }
                            )
                        except Exception as e:
                            # DEBUG only — window titles can carry sensitive
                            # text (document names, email subjects).
                            logger.debug("Skipping unreadable window: %s", e)
                    return {
                        "status": "success",
                        "windows": windows,
                        "count": len(windows),
                    }
                except ImportError as e:
                    logger.debug("pywinauto not available: %s", e)
                # Windows fallback: tasklist via subprocess
                try:
                    import subprocess

                    result = subprocess.run(
                        ["tasklist", "/fo", "csv", "/nh"],
                        capture_output=True,
                        stdin=subprocess.DEVNULL,
                        text=True,
                        # Locale codec, not utf-8: tasklist emits the OEM
                        # codepage. errors= only stops it raising.
                        errors="replace",
                        timeout=10,
                        check=False,
                    )
                    if result.returncode != 0:
                        return {
                            "status": "error",
                            "error": exit_error(
                                "tasklist", result.returncode, result.stderr
                            ),
                            "return_code": result.returncode,
                        }
                    for line in result.stdout.strip().splitlines()[:50]:
                        parts = line.strip('"').split('","')
                        if len(parts) >= 2:
                            windows.append({"process": parts[0], "pid": parts[1]})
                    return {
                        "status": "success",
                        "processes": windows,
                        "count": len(windows),
                        "note": "pywinauto not installed — showing processes instead of windows",
                    }
                except Exception as e:
                    return {"status": "error", "error": str(e)}
            elif system == "Darwin":
                # macOS: AppleScript via osascript (always present on Mac).
                # System Events returns every visible (non-background) process,
                # which is the equivalent of "open apps" for users.
                try:
                    import subprocess

                    script = (
                        'tell application "System Events" to get name of '
                        "every process whose background only is false"
                    )
                    result = subprocess.run(
                        ["osascript", "-e", script],
                        capture_output=True,
                        stdin=subprocess.DEVNULL,
                        text=True,
                        # Locale codec, not utf-8: tasklist emits the OEM
                        # codepage. errors= only stops it raising.
                        errors="replace",
                        timeout=10,
                        check=False,
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        # osascript returns names comma-space-separated.
                        names = [
                            x.strip()
                            for x in result.stdout.strip().split(",")
                            if x.strip()
                        ]
                        for nm in names:
                            windows.append({"title": nm, "process": nm})
                        return {
                            "status": "success",
                            "windows": windows,
                            "count": len(windows),
                            "note": (
                                "macOS: visible apps from System Events "
                                "(Mission Control equivalent)"
                            ),
                        }
                    if result.returncode != 0:
                        return {
                            "status": "error",
                            "error": exit_error(
                                "osascript", result.returncode, result.stderr
                            ),
                            "return_code": result.returncode,
                            "hint": (
                                "osascript may have been blocked by "
                                "accessibility permissions."
                            ),
                        }
                except (FileNotFoundError, subprocess.TimeoutExpired) as e:
                    logger.debug("osascript window listing unavailable: %s", e)
                return {
                    "status": "error",
                    "error": (
                        "Window listing failed on macOS. osascript may "
                        "have been blocked by accessibility permissions."
                    ),
                }
            else:
                try:
                    import subprocess

                    result = subprocess.run(
                        ["wmctrl", "-l"],
                        env=child_env(),
                        capture_output=True,
                        stdin=subprocess.DEVNULL,
                        text=True,
                        # Locale codec, not utf-8: tasklist emits the OEM
                        # codepage. errors= only stops it raising.
                        errors="replace",
                        timeout=5,
                        check=False,
                    )
                    if result.returncode != 0:
                        return {
                            "status": "error",
                            "error": exit_error(
                                "wmctrl -l", result.returncode, result.stderr
                            ),
                            "return_code": result.returncode,
                        }
                    for line in result.stdout.strip().splitlines():
                        parts = line.split(None, 3)
                        if len(parts) >= 4:
                            windows.append(
                                {
                                    "id": parts[0],
                                    "desktop": parts[1],
                                    "title": parts[3],
                                }
                            )
                    return {
                        "status": "success",
                        "windows": windows,
                        "count": len(windows),
                    }
                except (FileNotFoundError, subprocess.TimeoutExpired) as e:
                    logger.debug("wmctrl window listing unavailable: %s", e)
                return {
                    "status": "error",
                    "error": "Window listing not available. Install pywinauto (Windows) or wmctrl (Linux).",
                }
