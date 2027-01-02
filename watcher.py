"""
=============================================================================
Interactive PTY Watcher for /watch <path.txt>
=============================================================================
Wraps a live interactive shell (including `ssh username@ip`, `su`, `sudo`,
`vim`, `nano`, etc.) so keystrokes and prompts pass through in real time
while silently logging detected terminal errors and AI fix suggestions ONLY
into the user-specified .txt file.

- Linux / macOS: Uses Python's built-in `pty` module (zero extra packages).
- Windows: Uses `pywinpty` (ConPTY) when installed, or falls back to
  subprocess watch mode in chatbot.py.
=============================================================================
"""

from datetime import datetime
import os
import queue
import re
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from text_formatter import format_response


# ANSI escape sequence pattern (CSI, OSC, and simple 2-byte escapes)
_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[@-Z\\-_]"
)

# Common compiler, runtime, shell, and SSH error patterns
ERROR_PATTERNS: List[re.Pattern] = [
    re.compile(r"traceback \(most recent call last\):", re.IGNORECASE),
    re.compile(
        r"\b(?:syntaxerror|typeerror|nameerror|valueerror|indexerror|keyerror"
        r"|attributeerror|importerror|modulenotfounderror|zerodivisionerror"
        r"|filenotfounderror|indentationerror|runtimeerror|referenceerror"
        r"|segmentation fault)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:fatal error|error):", re.IGNORECASE),
    re.compile(r"\berror\[E\d+\]:", re.IGNORECASE),
    re.compile(r"\bundefined reference to\b", re.IGNORECASE),
    re.compile(r"\bcommand not found\b", re.IGNORECASE),
    re.compile(r"\bno such file or directory\b", re.IGNORECASE),
    re.compile(r"\bpermission denied\b", re.IGNORECASE),
    re.compile(r"\bis not recognized as an internal or external command\b", re.IGNORECASE),
    re.compile(r"\bcannot find the path specified\b", re.IGNORECASE),
    re.compile(r"\bnpm err!", re.IGNORECASE),
    re.compile(r"\bssh: connect to host\b|\bconnection refused\b|\bconnection timed out\b", re.IGNORECASE),
]


def strip_ansi(text: str) -> str:
    """Removes ANSI escape sequences and normalizes carriage returns."""
    cleaned = _ANSI_RE.sub("", text)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "")
    return cleaned


def contains_error(text: str) -> bool:
    """Returns True if cleaned terminal output matches a known error pattern."""
    return any(p.search(text) for p in ERROR_PATTERNS)


def append_error_entry(
    error_file: Optional[Path],
    error_text: str,
    provider_manager,
    command: Optional[str] = None,
    returncode: Optional[int] = None,
    show_in_terminal: bool = False,
) -> str:
    """
    Calls AI and writes the error fix suggestion to error_file (if provided)
    and/or prints it directly in the terminal (if show_in_terminal is True).
    """
    trimmed_error = error_text.strip()
    if not trimmed_error:
        return ""

    header_parts = []
    if command:
        header_parts.append(f"Command: {command}")
    if returncode is not None:
        header_parts.append(f"Exit Code: {returncode}")

    prompt = (
        "A terminal error occurred (possibly inside a local shell or remote SSH session). "
        "Give a concise, direct fix (1-4 lines or the exact corrected command).\n"
        f"OS: {sys.platform}\n"
        + ("\n".join(header_parts) + "\n" if header_parts else "")
        + f"Error Output:\n{trimmed_error[:2000]}"
    )

    response, _ = provider_manager.generate(prompt, [], silent=True)
    suggestion = (
        format_response(response)
        if response
        else "Unable to generate AI suggestion (no AI provider available)."
    )

    if show_in_terminal:
        print(f"\nSuggested Fix:\n{suggestion}\n", flush=True)

    if error_file is not None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta_lines = [f"Time: {timestamp}"] + header_parts
        entry = (
            "------------------------------------------------------------\n"
            + "\n".join(meta_lines)
            + f"\n\nError:\n{trimmed_error}\n\n"
            f"Suggested Fix:\n{suggestion}\n"
            "------------------------------------------------------------\n\n"
        )
        try:
            error_file.parent.mkdir(parents=True, exist_ok=True)
            with open(error_file, "a", encoding="utf-8") as f:
                f.write(entry)
        except OSError:
            pass

    return suggestion


class ErrorStreamWatcher:
    """
    Monitors live stripped terminal output in memory and dispatches detected
    error snippets to a background thread so interactive SSH/typing never lags.
    """

    def __init__(
        self,
        error_file: Optional[Path],
        provider_manager,
        cooldown_seconds: float = 5.0,
        settle_seconds: float = 0.6,
        show_in_terminal: bool = False,
    ):
        self.error_file = error_file
        self.provider_manager = provider_manager
        self.cooldown_seconds = cooldown_seconds
        self.settle_seconds = settle_seconds
        self.show_in_terminal = show_in_terminal

        self._buffer = ""
        self._pending_error_at: Optional[float] = None
        self._last_seen: Dict[str, float] = {}
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._worker = threading.Thread(target=self._run_worker, daemon=True)
        self._worker.start()

    def _run_worker(self) -> None:
        while True:
            snippet = self._queue.get()
            if snippet is None:
                self._queue.task_done()
                break
            try:
                append_error_entry(
                    self.error_file,
                    snippet,
                    self.provider_manager,
                    show_in_terminal=self.show_in_terminal,
                )
            except Exception:
                pass
            finally:
                self._queue.task_done()

    def feed(self, raw_chunk: str) -> None:
        """Processes a raw chunk of PTY output without printing anything."""
        cleaned = strip_ansi(raw_chunk)
        if not cleaned:
            return
        self._buffer = (self._buffer + cleaned)[-4000:]
        if contains_error(cleaned) and self._pending_error_at is None:
            self._pending_error_at = time.monotonic()

    def maybe_flush(self, force: bool = False) -> None:
        """Dispatches a buffered error snippet once output settles for a moment."""
        if self._pending_error_at is None:
            return
        if not force and (time.monotonic() - self._pending_error_at) < self.settle_seconds:
            return

        snippet = self._extract_error_snippet(self._buffer)
        self._pending_error_at = None
        if not snippet:
            return

        sig = self._signature(snippet)
        now = time.monotonic()
        if now - self._last_seen.get(sig, 0.0) < self.cooldown_seconds:
            return

        self._last_seen[sig] = now
        self._buffer = ""
        self._queue.put(snippet)

    @staticmethod
    def _signature(snippet: str) -> str:
        """Builds a stable deduplication key starting from the first error line."""
        lines = [ln.strip() for ln in snippet.splitlines() if ln.strip()]
        for idx, line in enumerate(lines):
            if contains_error(line):
                lines = lines[idx:]
                break
        return re.sub(r"\s+", " ", "\n".join(lines).lower())[:200]

    @staticmethod
    def _extract_error_snippet(buffer_text: str) -> str:
        """Returns the trailing lines centered around the detected error."""
        lines = [ln for ln in buffer_text.splitlines() if ln.strip()]
        if not lines:
            return ""
        # Keep the last 18 non-empty lines so tracebacks & gcc context are included
        tail = lines[-18:]
        # Start from the first matching error line if a Traceback/error begins earlier
        start_idx = 0
        for idx, line in enumerate(tail):
            if contains_error(line):
                start_idx = max(0, idx - 2)
                break
        return "\n".join(tail[start_idx:]).strip()

    def stop(self, timeout: float = 5.0) -> None:
        """Flushes pending errors and waits briefly for the background writer."""
        self.maybe_flush(force=True)
        self._queue.put(None)
        self._worker.join(timeout=timeout)


def _ensure_error_file(error_file: Path) -> bool:
    try:
        error_file.parent.mkdir(parents=True, exist_ok=True)
        if not error_file.exists():
            error_file.write_text("", encoding="utf-8")
        return True
    except OSError as err:
        print(f"\nError: Cannot open error suggestion file {error_file}: {err}\n")
        return False


def has_posix_pty() -> bool:
    """Returns True on Linux/macOS where built-in pty/termios are available."""
    return os.name != "nt"


def _resolve_posix_shell() -> str:
    """Finds an executable POSIX shell (handles minimal Linux/Docker images)."""
    import shutil
    candidates = [os.environ.get("SHELL"), "/bin/bash", "/bin/sh"]
    for cand in candidates:
        if not cand:
            continue
        if os.path.isabs(cand) and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
        resolved = shutil.which(cand)
        if resolved:
            return resolved
    return "/bin/sh"


def _write_all(fd: int, data: bytes) -> None:
    """Writes all bytes to a file descriptor, handling partial writes safely."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        try:
            n = os.write(fd, view[written:])
            if n <= 0:
                break
            written += n
        except BlockingIOError:
            time.sleep(0.005)
        except OSError:
            break


def run_posix_pty_watch(
    error_file: Optional[Path],
    provider_manager,
    show_in_terminal: bool = False,
) -> str:
    """
    Runs a real interactive PTY shell on Linux/macOS.
    Works seamlessly across `ssh username@ip`, `su`, `sudo`, `nano`, `vim`, etc.
    """
    import fcntl
    import pty
    import select
    import struct
    import termios
    import tty

    if error_file is not None and not _ensure_error_file(error_file):
        return "chat"

    shell = _resolve_posix_shell()
    watcher = ErrorStreamWatcher(
        error_file,
        provider_manager,
        show_in_terminal=show_in_terminal,
    )

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_tty = None

    def _copy_winsize(master_fd: int) -> None:
        try:
            packed = fcntl.ioctl(stdout_fd, termios.TIOCGWINSZ, b"\x00" * 8)
            rows, cols, xpix, ypix = struct.unpack("HHHH", packed)
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, xpix, ypix))
        except Exception:
            pass

    pid, master_fd = pty.fork()
    if pid == 0:
        # Child process: exec the user's real shell
        try:
            os.execvpe(shell, [shell], os.environ.copy())
        except OSError:
            os._exit(127)

    _copy_winsize(master_fd)
    prev_winch = signal.getsignal(signal.SIGWINCH)
    try:
        signal.signal(signal.SIGWINCH, lambda *_: _copy_winsize(master_fd))
    except Exception:
        pass

    stdin_open = sys.stdin.isatty() or not sys.stdin.closed
    try:
        if sys.stdin.isatty():
            try:
                old_tty = termios.tcgetattr(stdin_fd)
                tty.setraw(stdin_fd)
            except Exception:
                old_tty = None

        while True:
            watcher.maybe_flush()
            fds = [master_fd]
            if stdin_open:
                fds.append(stdin_fd)

            try:
                readable, _, _ = select.select(fds, [], [], 0.2)
            except (InterruptedError, OSError, ValueError):
                continue

            if master_fd in readable:
                try:
                    data = os.read(master_fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                _write_all(stdout_fd, data)
                watcher.feed(data.decode("utf-8", errors="replace"))

            if stdin_open and stdin_fd in readable:
                try:
                    user_bytes = os.read(stdin_fd, 1024)
                except OSError:
                    stdin_open = False
                    continue
                if not user_bytes:
                    stdin_open = False
                    continue
                _write_all(master_fd, user_bytes)
    finally:
        if old_tty is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_tty)
            except Exception:
                pass
        try:
            signal.signal(signal.SIGWINCH, prev_winch)
        except Exception:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        watcher.stop()

    return "quit"


def has_winpty() -> bool:
    """Returns True on Windows if optional `pywinpty` ConPTY support is installed."""
    try:
        import winpty  # noqa: F401
        return True
    except ImportError:
        return False


def run_windows_conpty_watch(
    error_file: Optional[Path],
    provider_manager,
    show_in_terminal: bool = False,
) -> str:
    """
    Runs a real interactive ConPTY shell on Windows using optional `pywinpty`.
    Works seamlessly across `ssh username@ip` and interactive CLI programs.
    """
    import winpty

    if error_file is not None and not _ensure_error_file(error_file):
        return "chat"

    shell = os.environ.get("COMSPEC", "cmd.exe")
    cols, rows = 120, 30
    try:
        sz = os.get_terminal_size()
        cols, rows = sz.columns, sz.lines
    except OSError:
        pass

    proc = winpty.PtyProcess.spawn(shell, dimensions=(rows, cols))
    watcher = ErrorStreamWatcher(
        error_file,
        provider_manager,
        show_in_terminal=show_in_terminal,
    )
    stop_event = threading.Event()

    def _read_output() -> None:
        while proc.isalive() and not stop_event.is_set():
            try:
                data = proc.read(4096)
                if data:
                    sys.stdout.write(data)
                    sys.stdout.flush()
                    watcher.feed(data)
                watcher.maybe_flush()
            except EOFError:
                break
            except Exception:
                break

    reader = threading.Thread(target=_read_output, daemon=True)
    reader.start()

    try:
        while proc.isalive():
            if os.name == "nt":
                import msvcrt
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    proc.write(ch)
                else:
                    time.sleep(0.01)
            else:
                break
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        stop_event.set()
        reader.join(timeout=1.0)
        watcher.stop()

    return "quit"
