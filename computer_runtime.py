"""Hermes Mini Computer subsystem: isolated virtual desktop + real Chrome + RFB stream + takeover lease.

All runtime state (browser profile, Xvnc socket, Xauthority, lease file, screenshots, logs) lives
strictly outside the repository under ``<store.data_dir>/computer/``.

Defaults are intentionally isolated from other desktops (:20/9222, :21/9223):
  - Display: ``:22`` (override via ``HERMES_MINI_COMPUTER_DISPLAY``)
  - Chrome CDP port: ``9224`` (override via ``HERMES_MINI_COMPUTER_CDP_PORT``)
  - Idle auto-sleep: 1800 s / 30 min (override via ``HERMES_MINI_COMPUTER_IDLE_SECONDS``, 0 disables)
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("hermes_mini.computer")

DEFAULT_DISPLAY = os.environ.get("HERMES_MINI_COMPUTER_DISPLAY", ":22").strip() or ":22"
DEFAULT_CDP_PORT = int(os.environ.get("HERMES_MINI_COMPUTER_CDP_PORT", "9224") or "9224")
DEFAULT_WIDTH = int(os.environ.get("HERMES_MINI_COMPUTER_WIDTH", "1440") or "1440")
DEFAULT_HEIGHT = int(os.environ.get("HERMES_MINI_COMPUTER_HEIGHT", "900") or "900")
DEFAULT_IDLE_SECONDS = int(os.environ.get("HERMES_MINI_COMPUTER_IDLE_SECONDS", "1800") or "1800")
DEFAULT_START_URL = os.environ.get("HERMES_MINI_COMPUTER_START_URL", "https://www.google.com").strip() or "https://www.google.com"

TICKET_TTL_SECONDS = 30.0
CLIPBOARD_MAX_BYTES = 256 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
IMAGE_MAX_BYTES = 15 * 1024 * 1024

BroadcastFn = Callable[[str, dict[str, Any]], Awaitable[None]]


def _viewer_hash(viewer_id: str) -> str:
    return hashlib.sha256(viewer_id.encode("utf-8")).hexdigest()[:12]


def _find_chrome_bin() -> str | None:
    env = os.environ.get("HERMES_MINI_CHROME_BIN", "").strip()
    if env and Path(env).exists():
        return env
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def is_local_terminal_backend() -> bool:
    """Whether the active terminal backend runs commands on this host (not docker/ssh/modal...).

    Same order as the hook package: terminal policy scope, then TERMINAL_ENV, then Hermes' raw
    config, then ``$HERMES_HOME/config.yaml``. Unset or ``"local"`` is local. Strictly read-only:
    it never creates the data directory or any file.
    """
    try:
        from tools.terminal_scope import TerminalPolicyRefusal, get_terminal_scope, terminal_env

        scope = get_terminal_scope()
        if isinstance(scope, TerminalPolicyRefusal):
            return False
        if scope is not None:
            backend = str(terminal_env("TERMINAL_ENV", "local") or "local").strip().lower()
            return backend in ("", "local")
    except Exception:  # noqa: BLE001 - fall back cleanly outside a full hermes runtime
        pass

    env_backend = os.environ.get("TERMINAL_ENV", "").strip().lower()
    if env_backend:
        return env_backend == "local"

    try:
        from hermes_cli.config import read_raw_config

        raw_cfg = read_raw_config()
        if isinstance(raw_cfg, dict):
            term = raw_cfg.get("terminal")
            if isinstance(term, dict):
                cfg_backend = str(term.get("backend") or "").strip().lower()
                if cfg_backend:
                    return cfg_backend == "local"
            return True
    except Exception:  # noqa: BLE001 - fall back to the direct config.yaml read
        pass

    try:
        cfg_path = _hermes_home() / "config.yaml"
        if cfg_path.is_file():
            import yaml

            raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict):
                term = raw_cfg.get("terminal")
                if isinstance(term, dict):
                    cfg_backend = str(term.get("backend") or "").strip().lower()
                    if cfg_backend:
                        return cfg_backend == "local"
    except Exception:  # noqa: BLE001 - a missing or unreadable config is not a remote backend
        pass

    return True


def is_computer_supported() -> bool:
    """Linux with a local terminal backend, whether or not Xvnc and Chrome are installed yet.

    Missing packages must not hide the button: installing them is the user's opt-in, and the
    install prompt is reached through that same button.
    """
    try:
        return sys.platform.startswith("linux") and is_local_terminal_backend()
    except Exception:  # noqa: BLE001
        return False


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.35):
            return True
    except OSError:
        return False


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # Check zombie state on Linux
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
        if ") Z " in stat:
            return False
    except OSError:
        pass
    return True

def _display_number(display: str) -> str | None:
    raw = str(display or "").strip()
    if raw.startswith(":"):
        num = raw[1:].split(".", 1)[0]
        if num.isdigit():
            return num
    return None


def _is_matching_xvnc_pid(pid: int, display: str, rfb_sock: Path) -> bool:
    if pid <= 0 or pid == os.getpid() or not _pid_alive(pid):
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    argv = [arg for arg in raw.decode("utf-8", errors="ignore").split("\x00") if arg]
    if not argv:
        return False
    exe_name = Path(argv[0]).name.lower()
    if "xvnc" not in exe_name:
        return False
    sock_str = str(rfb_sock)
    return sock_str in argv


def _find_orphaned_xvnc_pids(display: str, rfb_sock: Path, lock_path: Path | None = None) -> list[int]:
    candidates: list[int] = []
    seen: set[int] = set()
    if lock_path is not None:
        try:
            text = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
            pid = int(text) if text else 0
            if pid > 0 and _is_matching_xvnc_pid(pid, display, rfb_sock):
                candidates.append(pid)
                seen.add(pid)
        except Exception:
            pass
    proc_root = Path("/proc")
    if proc_root.is_dir():
        try:
            for entry in proc_root.iterdir():
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                if pid in seen:
                    continue
                if _is_matching_xvnc_pid(pid, display, rfb_sock):
                    candidates.append(pid)
                    seen.add(pid)
        except OSError:
            pass
    return candidates


def _terminate_pid(pid: int) -> None:
    if pid <= 0 or not _pid_alive(pid):
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except OSError:
            try:
                os.kill(pid, sig)
            except OSError:
                return
        deadline = time.time() + (2.5 if sig == signal.SIGTERM else 1.0)
        while time.time() < deadline:
            if not _pid_alive(pid):
                return
            time.sleep(0.1)



def _reap_if_exited(proc: subprocess.Popen[Any] | None) -> bool:
    if proc is None:
        return True
    return proc.poll() is not None


class MiniComputer:
    """Manages Mini's isolated Xvnc + Google Chrome desktop, takeover lease, and display tickets."""

    def __init__(
        self,
        data_dir: Path,
        *,
        display: str = DEFAULT_DISPLAY,
        cdp_port: int = DEFAULT_CDP_PORT,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        idle_seconds: int = DEFAULT_IDLE_SECONDS,
        broadcast: BroadcastFn | None = None,
    ) -> None:
        self.root = Path(data_dir) / "computer"
        self.profile_dir = self.root / "browser-profile"
        self.xdg_dir = self.root / "xdg"
        self.shots_dir = self.root / "shots"
        self.rfb_sock = self.root / "rfb.sock"
        self.xvnc_pid_path = self.root / "xvnc.pid"
        self.chrome_pid_path = self.root / "chrome.pid"
        self.xauth_path = self.root / "Xauthority"
        self.lease_path = self.root / "lease.json"
        self.env_path = self.root / "env"
        self.log_path = self.root / "launcher.log"

        self.display = display
        self.cdp_port = cdp_port
        self.width = width
        self.height = height
        self.idle_seconds = max(0, idle_seconds)
        self._broadcast = broadcast

        self._lock = threading.RLock()
        self._start_lock: asyncio.Lock | None = None
        self._xvnc_proc: subprocess.Popen[Any] | None = None
        self._chrome_proc: subprocess.Popen[Any] | None = None

        self._lease_holder: str = "agent"
        self._lease_viewer_id: str | None = None
        self._lease_viewer_hash: str | None = None
        self._lease_updated_at: float = time.time()

        # ticket -> (viewer_id, expires_at)
        self._tickets: dict[str, tuple[str, float]] = {}
        # Active RFB viewer connections count
        self._active_viewers: int = 0
        self._last_activity: float = time.time()
        self._idle_task: asyncio.Task[Any] | None = None
        self._watcher_task: asyncio.Task[Any] | None = None
        self._stopping: bool = False
        self._relaunch_times: list[float] = []

        self._viewer_conns: dict[str, int] = {}
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.lease_path.exists():
            self._write_lease_file()

    def set_broadcast(self, fn: BroadcastFn | None) -> None:
        self._broadcast = fn

    def _get_start_lock(self) -> asyncio.Lock:
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        return self._start_lock

    def touch_activity(self) -> None:
        self._last_activity = time.time()

    def has_active_viewers(self) -> bool:
        return self._active_viewers > 0

    def viewer_connected(self) -> None:
        self._active_viewers += 1
        self.touch_activity()

    def viewer_disconnected(self) -> None:
        self._active_viewers = max(0, self._active_viewers - 1)
        self.touch_activity()

    # ---------- Support & Status ----------

    def is_supported(self) -> bool:
        return is_computer_supported()

    def is_installed(self) -> bool:
        return bool(shutil.which("Xvnc") and _find_chrome_bin())

    def _saved_xvnc_pid(self) -> int | None:
        try:
            raw = self.xvnc_pid_path.read_text(encoding="utf-8").strip()
            return int(raw) if raw else None
        except Exception:
            return None

    def is_running(self) -> bool:
        if not self.rfb_sock.exists():
            return False
        if self._xvnc_proc is not None and not _reap_if_exited(self._xvnc_proc):
            return True
        pid = self._saved_xvnc_pid()
        if pid and _pid_alive(pid):
            return True
        # Fallback: check if Xvnc socket is actually connectable
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.3)
            sock.connect(str(self.rfb_sock))
            sock.close()
            return True
        except OSError:
            return False

    def lease_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "holder": self._lease_holder,
                "viewer_hash": self._lease_viewer_hash if self._lease_holder == "human" else None,
                "updated_at": int(self._lease_updated_at),
            }

    def human_holds(self) -> bool:
        with self._lock:
            return self._lease_holder == "human"

    def viewer_holds(self, viewer_id: str | None) -> bool:
        if not viewer_id:
            return False
        with self._lock:
            return self._lease_holder == "human" and self._lease_viewer_id == viewer_id

    def status_snapshot(self) -> dict[str, Any]:
        running = self.is_running()
        return {
            "supported": self.is_supported(),
            "installed": self.is_installed(),
            "running": running,
            "display": self.display,
            "cdp_port": self.cdp_port,
            "width": self.width,
            "height": self.height,
            "lease": self.lease_snapshot(),
            "active_viewers": self._active_viewers,
        }

    def _write_lease_file(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            payload = {
                "holder": self._lease_holder,
                "viewer_hash": self._lease_viewer_hash if self._lease_holder == "human" else None,
                "updated_at": self._lease_updated_at,
                "cdp_port": self.cdp_port,
                "display": self.display,
            }
            tmp = self.lease_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.lease_path)
        except OSError as exc:
            log.warning("mini computer: failed to write lease file: %s", exc)

    def _write_env_file(self) -> None:
        try:
            lines = [
                f"DISPLAY={self.display}",
                f"XAUTHORITY={self.xauth_path}",
                f"XDG_CONFIG_HOME={self.xdg_dir}",
                f"XDG_CACHE_HOME={self.xdg_dir / '.cache'}",
                f"XDG_DATA_HOME={self.xdg_dir / '.local-share'}",
                f"HERMES_MINI_COMPUTER_CDP_PORT={self.cdp_port}",
            ]
            self.env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.chmod(self.env_path, 0o600)
        except OSError as exc:
            log.warning("mini computer: failed to write env file: %s", exc)

    def _desktop_env(self) -> dict[str, str]:
        env: dict[str, str] = {
            "DISPLAY": self.display,
            "XAUTHORITY": str(self.xauth_path),
            "XDG_CONFIG_HOME": str(self.xdg_dir),
            "XDG_CACHE_HOME": str(self.xdg_dir / ".cache"),
            "XDG_DATA_HOME": str(self.xdg_dir / ".local-share"),
            "CHROME_DISABLE_CRASH_DIALOG": "1",
        }
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE"):
            val = os.environ.get(key)
            if val:
                env[key] = val
        return env

    # ---------- Lifecycle (Start / Stop / Idle Sleep) ----------

    def _ensure_xauth(self) -> None:
        self.xauth_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.xauth_path.exists():
            cookie = secrets.token_hex(16)
            xauth_bin = shutil.which("xauth")
            if xauth_bin:
                subprocess.run(
                    [xauth_bin, "-f", str(self.xauth_path), "add", self.display, ".", cookie],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=5,
                )
            else:
                self.xauth_path.touch(mode=0o600)

    def _cleanup_orphaned_display(self) -> None:
        """Terminate any orphaned Xvnc holding this display slot and remove stale X11 lock/socket files."""
        num = _display_number(self.display)
        lock_path = Path(f"/tmp/.X{num}-lock") if num else None
        x11_sock = Path(f"/tmp/.X11-unix/X{num}") if num else None

        orphans = _find_orphaned_xvnc_pids(self.display, self.rfb_sock, lock_path)
        for pid in orphans:
            log.warning("mini computer: cleaning up orphaned Xvnc pid=%s on display %s", pid, self.display)
            _terminate_pid(pid)

        # Only clear lock/socket files when no Hermes Xvnc orphan remains AND no live unrelated server owns the lock.
        if not _find_orphaned_xvnc_pids(self.display, self.rfb_sock, lock_path):
            lock_owner_alive = False
            if lock_path is not None and lock_path.exists():
                try:
                    raw_pid = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
                    lock_pid = int(raw_pid) if raw_pid else 0
                    lock_owner_alive = lock_pid > 0 and _pid_alive(lock_pid)
                except Exception:
                    lock_owner_alive = False
            if not lock_owner_alive:
                for stale in (lock_path, x11_sock):
                    if stale is not None and (stale.exists() or stale.is_symlink()):
                        try:
                            stale.unlink()
                        except OSError:
                            pass

    def _start_sync(self) -> dict[str, Any]:
        if not self.is_supported():
            raise RuntimeError(
                "Mini Computer is supported only on Linux hosts with a local terminal backend "
                "(remote backends such as docker or ssh cannot show their desktop here)."
            )
        xvnc_bin = shutil.which("Xvnc")
        chrome_bin = _find_chrome_bin()
        if not xvnc_bin or not chrome_bin:
            raise RuntimeError("Xvnc or Google Chrome is not installed on this host.")

        self.root.mkdir(parents=True, exist_ok=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.xdg_dir.mkdir(parents=True, exist_ok=True)
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_xauth()
        self._write_env_file()

        log_fh = open(self.log_path, "ab")
        try:
            # 1. Start Xvnc if not running
            if not self.is_running():
                self._cleanup_orphaned_display()
                if self.rfb_sock.exists():
                    try:
                        self.rfb_sock.unlink()
                    except OSError:
                        pass
                xvnc_cmd = [
                    xvnc_bin,
                    self.display,
                    "-geometry",
                    f"{self.width}x{self.height}",
                    "-depth",
                    "24",
                    "-dpi",
                    "96",
                    "-rfbport",
                    "-1",
                    "-rfbunixpath",
                    str(self.rfb_sock),
                    "-rfbunixmode",
                    "0600",
                    "-SecurityTypes",
                    "None",
                    "-BlacklistThreshold",
                    "0",
                    "-AlwaysShared",
                    "-AcceptSetDesktopSize",
                    "-FrameRate",
                    "30",
                    "-SendCutText=1",
                    "-SendPrimary=0",
                    "-MaxCutText",
                    str(CLIPBOARD_MAX_BYTES),
                    "-desktop",
                    "Mini",
                    "-auth",
                    str(self.xauth_path),
                    "-nolisten",
                    "tcp",
                ]
                self._xvnc_proc = subprocess.Popen(
                    xvnc_cmd,
                    stdout=log_fh,
                    stderr=log_fh,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
                deadline = time.time() + 8.0
                while time.time() < deadline:
                    if self.is_running():
                        break
                    if _reap_if_exited(self._xvnc_proc):
                        raise RuntimeError("Xvnc exited unexpectedly during startup.")
                    time.sleep(0.15)
                if not self.is_running():
                    raise RuntimeError("Timed out waiting for Mini's virtual display.")
                if self._xvnc_proc is not None:
                    try:
                        self.xvnc_pid_path.write_text(str(self._xvnc_proc.pid), encoding="utf-8")
                    except OSError:
                        pass

            # 2. Start regular Google Chrome (NO --enable-automation!) if CDP port is not yet up
            if not _is_port_open(self.cdp_port):
                self._launch_chrome_with_log(chrome_bin, log_fh)
        finally:
            log_fh.close()

        self.touch_activity()
        return self.status_snapshot()

    def _launch_chrome_with_log(self, chrome_bin: str, log_fh: Any) -> None:
        # Clean stale profile singleton locks if Chrome was previously killed
        for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lp = self.profile_dir / lock_name
            if lp.exists() or lp.is_symlink():
                try:
                    lp.unlink()
                except OSError:
                    pass

        chrome_cmd = [
            chrome_bin,
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.cdp_port}",
            "--remote-debugging-address=127.0.0.1",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
            "--disable-infobars",
            "--disable-session-crashed-bubble",
            "--password-store=basic",
            f"--window-size={self.width},{self.height}",
            "--window-position=0,0",
            "--start-maximized",
        ]
        if os.geteuid() == 0:
            chrome_cmd.extend(["--no-sandbox", "--test-type"])
        chrome_cmd.append(DEFAULT_START_URL)

        self._chrome_proc = subprocess.Popen(
            chrome_cmd,
            env=self._desktop_env(),
            stdout=log_fh,
            stderr=log_fh,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.time() + 12.0
        while time.time() < deadline:
            if _is_port_open(self.cdp_port):
                break
            if _reap_if_exited(self._chrome_proc):
                break
            time.sleep(0.2)
        if self._chrome_proc is not None:
            try:
                self.chrome_pid_path.write_text(str(self._chrome_proc.pid), encoding="utf-8")
            except OSError:
                pass

    def _relaunch_chrome_sync(self) -> bool:
        if self._stopping or not self.is_running():
            return False
        chrome_bin = _find_chrome_bin()
        if not chrome_bin:
            return False
        with open(self.log_path, "ab") as log_fh:
            self._launch_chrome_with_log(chrome_bin, log_fh)
        self.touch_activity()
        return True

    async def start(self) -> dict[str, Any]:
        async with self._get_start_lock():
            self._stopping = False
            self._relaunch_times.clear()
            was_running = self.is_running()
            snap = await asyncio.to_thread(self._start_sync)
            self._ensure_idle_watchdog()
            self._ensure_chrome_watcher()
            if not was_running and self._broadcast:
                await self._broadcast("display.status", snap)
            return snap

    def _terminate_proc(self, proc: subprocess.Popen[Any] | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    def _terminate_pid_file(self, pid_path: Path) -> None:
        try:
            raw = pid_path.read_text(encoding="utf-8").strip()
            pid = int(raw) if raw else 0
        except Exception:
            pid = 0
        try:
            pid_path.unlink()
        except OSError:
            pass
        if pid <= 0 or not _pid_alive(pid):
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)
            except OSError:
                try:
                    os.kill(pid, sig)
                except OSError:
                    return
            deadline = time.time() + (2.5 if sig == signal.SIGTERM else 1.0)
            while time.time() < deadline:
                if not _pid_alive(pid):
                    return
                time.sleep(0.1)

    def _stop_sync(self) -> dict[str, Any]:
        if self._chrome_proc is not None:
            self._terminate_proc(self._chrome_proc)
            self._chrome_proc = None
            try:
                self.chrome_pid_path.unlink()
            except OSError:
                pass
        else:
            self._terminate_pid_file(self.chrome_pid_path)
        if self._xvnc_proc is not None:
            self._terminate_proc(self._xvnc_proc)
            self._xvnc_proc = None
            try:
                self.xvnc_pid_path.unlink()
            except OSError:
                pass
        else:
            self._terminate_pid_file(self.xvnc_pid_path)
        self._cleanup_orphaned_display()
        if self.rfb_sock.exists():
            try:
                self.rfb_sock.unlink()
            except OSError:
                pass
        with self._lock:
            self._lease_holder = "agent"
            self._lease_viewer_id = None
            self._lease_viewer_hash = None
            self._lease_updated_at = time.time()
            self._write_lease_file()
        return self.status_snapshot()

    async def stop(self) -> dict[str, Any]:
        self._stopping = True
        cur = asyncio.current_task()
        if self._watcher_task and not self._watcher_task.done() and self._watcher_task is not cur:
            self._watcher_task.cancel()
            self._watcher_task = None
        if self._idle_task and not self._idle_task.done() and self._idle_task is not cur:
            self._idle_task.cancel()
            self._idle_task = None
        async with self._get_start_lock():
            snap = await asyncio.to_thread(self._stop_sync)
            if self._broadcast:
                await self._broadcast("display.status", snap)
            return snap

    def _ensure_chrome_watcher(self, poll_seconds: float = 1.5, relaunch_delay: float = 0.8) -> None:
        if self._watcher_task and not self._watcher_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _watch() -> None:
            try:
                while not self._stopping:
                    await asyncio.sleep(poll_seconds)
                    if self._stopping or not self.is_running():
                        return
                    chrome_gone = (
                        (self._chrome_proc is not None and _reap_if_exited(self._chrome_proc))
                        or not _is_port_open(self.cdp_port)
                    )
                    if not chrome_gone:
                        continue
                    now = time.time()
                    self._relaunch_times = [t for t in self._relaunch_times if now - t < 15.0]
                    if len(self._relaunch_times) >= 3:
                        log.warning("mini computer: Chrome exited 3 times in 15s; pausing auto-relaunch")
                        return
                    self._relaunch_times.append(now)
                    await asyncio.sleep(relaunch_delay)
                    async with self._get_start_lock():
                        if self._stopping or not self.is_running():
                            return
                        if not _is_port_open(self.cdp_port):
                            log.info("mini computer: Chrome closed; relaunching fresh window")
                            await asyncio.to_thread(self._relaunch_chrome_sync)
            except asyncio.CancelledError:
                return

        self._watcher_task = loop.create_task(_watch())

    def _ensure_idle_watchdog(self) -> None:
        if self.idle_seconds <= 0:
            return
        if self._idle_task and not self._idle_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _watchdog() -> None:
            try:
                while True:
                    await asyncio.sleep(60)
                    if not self.is_running():
                        return
                    if self._active_viewers > 0 or self.human_holds():
                        self.touch_activity()
                        continue
                    if (time.time() - self._last_activity) >= self.idle_seconds:
                        log.info("mini computer: sleeping after %ss idle", self.idle_seconds)
                        await self.stop()
                        return
            except asyncio.CancelledError:
                return

        self._idle_task = loop.create_task(_watchdog())

    # ---------- Tickets & Control Lease ----------

    def _prune_tickets(self) -> None:
        now = time.time()
        expired = [k for k, (_, exp) in self._tickets.items() if exp <= now]
        for k in expired:
            self._tickets.pop(k, None)

    def mint_observe(self, viewer_id: str | None = None) -> dict[str, Any]:
        if not self.is_running():
            raise RuntimeError("Mini Computer is stopped. Start it first via display.start.")
        vid = (viewer_id or "").strip() or secrets.token_urlsafe(16)
        ticket = secrets.token_urlsafe(24)
        with self._lock:
            self._prune_tickets()
            self._tickets[ticket] = (vid, time.time() + TICKET_TTL_SECONDS)
        self.touch_activity()
        snap = self.status_snapshot()
        return {
            **snap,
            "ticket": ticket,
            "viewer_id": vid,
            "path": "/api/plugins/hermes-mini/computer/ws",
        }

    def consume_ticket(self, ticket: str) -> str | None:
        if not ticket:
            return None
        with self._lock:
            self._prune_tickets()
            entry = self._tickets.pop(ticket, None)
            if not entry:
                return None
            vid, exp = entry
            if exp <= time.time():
                return None
            return vid

    async def acquire_lease(self, viewer_id: str) -> dict[str, Any]:
        vid = (viewer_id or "").strip()
        if not vid:
            raise RuntimeError("viewer_id is required to acquire control.")
        with self._lock:
            self._lease_holder = "human"
            self._lease_viewer_id = vid
            self._lease_viewer_hash = _viewer_hash(vid)
            self._lease_updated_at = time.time()
            self._write_lease_file()
            lease = self.lease_snapshot()
        self.touch_activity()
        if self._broadcast:
            await self._broadcast("display.lease", {"lease": lease})
        return {"ok": True, "lease": lease}

    async def release_lease(self, viewer_id: str | None = None) -> dict[str, Any]:
        vid = (viewer_id or "").strip()
        with self._lock:
            if self._lease_holder == "human" and (not vid or self._lease_viewer_id == vid):
                self._lease_holder = "agent"
                self._lease_viewer_id = None
                self._lease_viewer_hash = None
                self._lease_updated_at = time.time()
                self._write_lease_file()
            lease = self.lease_snapshot()
        self.touch_activity()
        if self._broadcast:
            await self._broadcast("display.lease", {"lease": lease})
        return {"ok": True, "lease": lease}

    # ---------- Clipboard (Human-Lease Gated) ----------

    def read_clipboard_sync(self, which: str = "clipboard") -> str:
        if not self.is_running():
            raise RuntimeError("Mini Computer is not running.")
        xclip_bin = shutil.which("xclip")
        if not xclip_bin:
            return ""
        sel = "primary" if which == "primary" else "clipboard"
        done = subprocess.run(
            [xclip_bin, "-selection", sel, "-o"],
            env=self._desktop_env(),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=3,
        )
        if done.returncode != 0:
            return ""
        return done.stdout[:CLIPBOARD_MAX_BYTES].decode("utf-8", errors="replace")

    def write_clipboard_image_sync(self, data: bytes, mime: str) -> None:
        if not self.is_running():
            raise RuntimeError("Mini Computer is not running.")
        xclip_bin = shutil.which("xclip")
        if not xclip_bin:
            raise RuntimeError("xclip is not installed on this host.")
        target = mime
        payload = data
        if mime != "image/png":
            try:
                from PIL import Image

                with Image.open(io.BytesIO(data)) as img:
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                payload = buf.getvalue()
                target = "image/png"
            except Exception:
                pass
        done = subprocess.run(
            [xclip_bin, "-selection", "clipboard", "-t", target, "-i"],
            input=payload,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self._desktop_env(),
            timeout=5,
        )
        if done.returncode != 0:
            raise RuntimeError(f"xclip exited {done.returncode}")


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # documented plugin-safe helper

        return Path(get_hermes_home())
    except Exception:  # noqa: BLE001 - importable from a test harness without Hermes
        raw = os.environ.get("HERMES_HOME", "").strip()
        return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def _computer_data_dir() -> Path:
    return _hermes_home() / "data" / "hermes-mini"


_NODE_VERSION_CACHE: dict[str, int] = {}


def _node_major(bin_path: str) -> int:
    cached = _NODE_VERSION_CACHE.get(bin_path)
    if cached is not None:
        return cached
    major = 0
    try:
        out = subprocess.check_output([bin_path, "-v"], text=True, timeout=3, stderr=subprocess.DEVNULL).strip()
        if out.startswith("v"):
            major = int(out[1:].split(".", 1)[0])
    except Exception:
        major = 0
    _NODE_VERSION_CACHE[bin_path] = major
    return major


def find_node_bin() -> str | None:
    """Return a Node 22+ binary (preferring Hermes' bundled Node, then PATH)."""
    candidates: list[str] = []
    tools_dir = _hermes_home() / "tools"
    if tools_dir.is_dir():
        for cand in sorted(tools_dir.glob("node-*/bin/node"), reverse=True):
            if cand.is_file() and os.access(cand, os.X_OK):
                candidates.append(str(cand))
    found = shutil.which("node")
    if found and found not in candidates:
        candidates.append(found)
    for cand in candidates:
        if _node_major(cand) >= 22:
            return cand
    return None


def missing_packages() -> list[str]:
    missing: list[str] = []
    if not shutil.which("Xvnc"):
        missing.append("TigerVNC virtual display (Xvnc)")
    if not _find_chrome_bin():
        missing.append("Google Chrome or Chromium")
    return missing


def has_active_viewers_from_disk() -> bool:
    """Cross-process check (used by gateway hooks) for active Remote Computer viewers."""
    path = _computer_data_dir() / "computer" / "viewers.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        count = int(data.get("active_viewers", 0) or 0)
        updated = float(data.get("updated_at", 0) or 0)
        pid = int(data.get("pid", 0) or 0)
        if count <= 0:
            return False
        if pid > 0 and not _pid_alive(pid):
            return False
        # Guard against stale files older than 12 hours
        return (time.time() - updated) < 43200
    except Exception:
        return False


def is_computer_installed() -> bool:
    return sys.platform.startswith("linux") and bool(shutil.which("Xvnc") and _find_chrome_bin())


def _write_viewers_file(root: Path, count: int) -> None:
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / "viewers.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"active_viewers": max(0, int(count)), "pid": os.getpid(), "updated_at": time.time()}),
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except OSError:
        pass


_orig_viewer_connected = MiniComputer.viewer_connected
_orig_viewer_disconnected = MiniComputer.viewer_disconnected
_orig_status_snapshot = MiniComputer.status_snapshot


def _vc(self: MiniComputer, viewer_id: str | None = None) -> None:
    _orig_viewer_connected(self)
    if viewer_id:
        with self._lock:
            self._viewer_conns[viewer_id] = self._viewer_conns.get(viewer_id, 0) + 1
    _write_viewers_file(self.root, self._active_viewers)


def _vd(self: MiniComputer, viewer_id: str | None = None) -> None:
    _orig_viewer_disconnected(self)
    release_holder = False
    if viewer_id:
        with self._lock:
            left = max(0, self._viewer_conns.get(viewer_id, 1) - 1)
            if left == 0:
                self._viewer_conns.pop(viewer_id, None)
                if self._lease_holder == "human" and self._lease_viewer_id == viewer_id:
                    self._lease_holder = "agent"
                    self._lease_viewer_id = None
                    self._lease_viewer_hash = None
                    self._lease_updated_at = time.time()
                    self._write_lease_file()
                    release_holder = True
            else:
                self._viewer_conns[viewer_id] = left
    _write_viewers_file(self.root, self._active_viewers)


def _ss(self: MiniComputer) -> dict[str, Any]:
    snap = _orig_status_snapshot(self)
    if snap.get("running"):
        self._ensure_idle_watchdog()
    snap["missing"] = missing_packages()
    snap["node_ok"] = bool(find_node_bin())
    return snap


MiniComputer.viewer_connected = _vc  # type: ignore[method-assign]
MiniComputer.viewer_disconnected = _vd  # type: ignore[method-assign]
MiniComputer.status_snapshot = _ss  # type: ignore[method-assign]

_SINGLETON_LOCK = threading.Lock()
_SINGLETON: MiniComputer | None = None
_SINGLETON_HOME: Path | None = None


def get_computer() -> MiniComputer:
    global _SINGLETON, _SINGLETON_HOME
    data_dir = _computer_data_dir()
    with _SINGLETON_LOCK:
        if _SINGLETON is None or _SINGLETON_HOME != data_dir:
            _SINGLETON = MiniComputer(data_dir=data_dir)
            _SINGLETON_HOME = data_dir
        return _SINGLETON


def _cli() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    comp = get_computer()
    if cmd == "status":
        print(json.dumps(comp.status_snapshot()))
        return 0
    if cmd == "ensure":
        snap = comp._start_sync()
        print(json.dumps(snap))
        return 0
    if cmd == "stop":
        snap = comp._stop_sync()
        print(json.dumps(snap))
        return 0
    sys.stderr.write(f"Unknown command: {cmd}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
