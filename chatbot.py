#!/usr/bin/env python3
"""
Simple Terminal AI Chatbot
A minimalist terminal chatbot with multi-provider automatic fallback
(Groq -> OpenRouter -> Ollama) and automatic session cleanup on exit.
"""

import atexit
from contextlib import contextmanager
from datetime import datetime
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple


@contextmanager
def _slow_notice(delay: float = 1.0, message: str = "Please wait, your answer is preparing..."):
    """Prints a plain-text waiting message only if an operation takes longer than `delay` seconds."""
    shown = threading.Event()

    def _notify():
        shown.set()
        print(f"\n{message}", flush=True)

    timer = threading.Timer(delay, _notify)
    timer.daemon = True
    timer.start()
    try:
        yield shown
    finally:
        timer.cancel()

from config import (
    APP_NAME,
    APP_VERSION,
    cleanup_local_data,
    init_global_env,
    save_api_key_to_env,
)
from database import ChatDatabase
from file_manager import resolve_path as fs_resolve_path, try_handle_fs_request
from gui_control import handle_gui_request, has_pyautogui
from project_agent import handle_project_request
from launcher import (
    show_configure_menu,
    show_main_menu,
    show_pc_health_menu,
    show_provider_select_menu,
    show_watch_mode_menu,
    show_watch_suggestions_menu,
)
from pc_health import get_pc_health_report, get_resource_usage_report
from text_formatter import format_response
from providers import MultiProviderManager, reload_env_vars
from watcher import (
    append_error_entry,
    has_posix_pty,
    has_winpty,
    run_posix_pty_watch,
    run_windows_conpty_watch,
)
from web_tools import (
    build_search_context,
    deep_research,
    detect_web_intent,
    extract_weather_location,
    fetch_live_weather,
    format_sources_footer,
    smart_web_search,
    web_search,
)


SLASH_COMMANDS_INFO: List[Tuple[str, str]] = [
    ("/new", "Start a new conversation"),
    ("/sessions", "List conversations"),
    ("/switch", "Switch conversation by ID"),
    ("/summarize", "Summarize current conversation"),
    ("/model", "View or switch active model"),
    ("/provider", "Display active provider"),
    ("/showproviders", "Show all providers and status"),
    ("/groq", "Switch to Groq (Primary)"),
    ("/openrouter", "Switch to OpenRouter (Secondary)"),
    ("/ollama", "Switch to Ollama (Fallback)"),
    ("/key", "View or update API key"),
    ("/file", "Solve question(s) in a .txt file"),
    ("/watch", "Silent watched terminal mode"),
    ("/health", "Check PC health (CPU, RAM, disk, battery)"),
    ("/fs", "Manage files, folders, PDFs, and Downloads"),
    ("/project", "AI coding assistant for a project folder"),
    ("/gui", "Control VS Code with mouse and keyboard"),
    ("/clear", "Clear current chat history"),
    ("/help", "Show help message"),
    ("/exit", "Enter watched mode or exit"),
    ("/quit", "Exit chatbot completely"),
]
SLASH_COMMANDS = tuple(cmd for cmd, _ in SLASH_COMMANDS_INFO)


def _enable_readline_navigation() -> None:
    """Fallback readline navigation (arrow-key history & Tab completion in RAM)."""
    try:
        import readline
    except ImportError:
        return

    try:
        def _completer(text: str, state: int):
            if text.startswith("/"):
                matches = [c for c in SLASH_COMMANDS if c.startswith(text.lower())]
                return matches[state] if state < len(matches) else None
            return None

        readline.set_completer(_completer)
        readline.set_completer_delims(" \t\n")
        doc = readline.__doc__ or ""
        if "libedit" in doc:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
    except Exception:
        pass


def _build_prompt_reader():
    """
    Returns an interactive prompt reader function:
    - Uses prompt_toolkit when available on a real TTY for true live Up/Down
      command history, editing, and instant '/' slash-command dropdown menu.
    - Falls back cleanly to readline + input() otherwise.
    All history stays strictly in RAM (zero files written to disk).
    """
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.completion import Completer, Completion
            from prompt_toolkit.history import InMemoryHistory
            from prompt_toolkit.styles import Style

            class _SlashCompleter(Completer):
                def get_completions(self, document, complete_event):
                    text = document.text_before_cursor
                    if not text.startswith("/") or " " in text:
                        return
                    needle = text.lower()
                    for cmd_name, desc in SLASH_COMMANDS_INFO:
                        if cmd_name.startswith(needle):
                            yield Completion(
                                cmd_name,
                                start_position=-len(text),
                                display_meta=desc,
                            )

            mono_style = Style.from_dict({
                "completion-menu": "bg:#262626 #e4e4e4",
                "completion-menu.completion.current": "bg:#e4e4e4 #121212",
                "completion-menu.meta.completion": "bg:#262626 #9e9e9e",
                "completion-menu.meta.completion.current": "bg:#e4e4e4 #333333",
            })

            session = PromptSession(
                history=InMemoryHistory(),
                completer=_SlashCompleter(),
                complete_while_typing=True,
                style=mono_style,
            )
            return lambda prompt_text="You: ": session.prompt(prompt_text)
        except Exception:
            pass

    _enable_readline_navigation()
    return input


def print_startup_header(provider_manager: MultiProviderManager, persist: bool = False) -> None:
    """Prints a clean, minimal Ollama-style startup header for interactive mode."""
    active = provider_manager.get_current_provider()
    model_name = getattr(active, "model", "")
    provider_line = f"{active.display_name} ({model_name})" if model_name else active.display_name
    memory_line = "Persistent (--save)" if persist else "Auto-Clear (RAM only, clears on exit)"
    print(f"\n{APP_NAME} v{APP_VERSION}")
    print(f"Provider : {provider_line}")
    print(f"Memory   : {memory_line}")
    print("Type '/' for commands | Up/Down for history | /quit to exit\n")


def print_help(persist: bool = False):
    """Prints list of supported commands."""
    mode_note = "Persistent (--save)" if persist else "Auto-Clear (clears on exit)"
    print(f"""
Commands ({mode_note}):
  /new [title]    - Start a new conversation
  /sessions       - List conversations
  /switch <id>    - Switch to another conversation by ID
  /summarize      - Summarize the current conversation (alias: /summary)
  /model [name]   - View or switch the active model (alias: /models)
  /provider       - Display current active provider
  /showproviders  - Show all providers, status, and priority
  /groq           - Switch to Groq (Primary)
  /openrouter     - Switch to OpenRouter (Secondary)
  /ollama         - Switch to Ollama (Fallback)
  /key            - View or update your AI API key
  /file <path>    - Read question from text file and write solution to it
  /watch <path>   - Watched terminal mode (writes error fixes only to <path>)
  /clear          - Clear current conversation history
  /help           - Show this help message (alias: /?)
  /exit           - Enter watched terminal mode (or press Enter to exit)
  /quit           - Exit the chatbot completely

Tips: Use Up/Down arrows for prompt history and Tab to autocomplete /commands.
      Web search and deep research trigger automatically when needed.
""")


def _save_and_activate_key(
    target: str,
    clean_key: str,
    provider_manager: MultiProviderManager,
    persist: bool = False,
    session_env_keys: Optional[Set[str]] = None,
) -> str:
    """Sets an API key for the given provider and activates it immediately."""
    var_name = "OPENROUTER_API_KEY" if target == "openrouter" else "GROQ_API_KEY"
    save_api_key_to_env(var_name, clean_key, persist=persist)
    if session_env_keys is not None:
        session_env_keys.add(var_name)
    if persist:
        reload_env_vars(override=True)
    provider_manager.providers[target].refresh_config()
    provider_manager.current_provider_name = target
    label = provider_manager.providers[target].display_name
    if persist:
        return f"{label} API key saved to ~/.terminal_ai_chatbot/.env and activated!"
    return f"{label} API key activated for this session (clears on exit)."


def apply_and_save_key(
    key: str,
    provider_manager: MultiProviderManager,
    persist: bool = False,
    session_env_keys: Optional[Set[str]] = None,
) -> str:
    """Validates and applies an API key in-memory (or persists in --save mode)."""
    clean = key.strip()
    if not clean or len(clean) < 15:
        return "Invalid key provided (too short). Key was not saved."

    target = "openrouter" if clean.startswith("sk-or-") else "groq"
    return _save_and_activate_key(
        target, clean, provider_manager, persist=persist, session_env_keys=session_env_keys
    )


def ensure_api_keys(
    provider_manager: MultiProviderManager,
    persist: bool = False,
    session_env_keys: Optional[Set[str]] = None,
):
    """Prompts for an API key on first run if no provider is configured or reachable."""
    groq_p = provider_manager.providers.get("groq")
    or_p = provider_manager.providers.get("openrouter")
    ollama_p = provider_manager.providers.get("ollama")

    if not groq_p.is_configured() and not or_p.is_configured() and not ollama_p.is_reachable():
        print("No active AI provider detected.")
        print("Get a free Groq key at: https://console.groq.com/keys")
        print("Or an OpenRouter key at: https://openrouter.ai/keys")
        try:
            user_key = input("Enter API Key (Groq 'gsk_...' or OpenRouter 'sk-or-...'): ").strip()
            if user_key:
                msg = apply_and_save_key(
                    user_key,
                    provider_manager,
                    persist=persist,
                    session_env_keys=session_env_keys,
                )
                print(f"\n{msg}\n")
        except (KeyboardInterrupt, EOFError):
            sys.exit(0)


SOLUTION_MARKER = "\n\nSolution:\n\n"


def _parse_file_args(arg_str: str) -> Tuple[Optional[Path], Optional[Path]]:
    """Parses one or two file paths from user input, preserving Windows backslashes."""
    raw = arg_str.strip()
    if not raw:
        return None, None
    try:
        tokens = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError:
        tokens = [raw]

    cleaned = [t.strip("\"'") for t in tokens if t.strip("\"'")]
    if not cleaned:
        return None, None
    input_path = Path(cleaned[0]).expanduser()
    output_path = Path(cleaned[1]).expanduser() if len(cleaned) > 1 else None
    return input_path, output_path


def _read_text_file(path: Path) -> str:
    """Reads text file content safely across UTF-8 and fallback encodings."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1", errors="replace")


def solve_text_file(
    input_path: Path,
    output_path: Optional[Path],
    provider_manager: MultiProviderManager,
    history: List[Dict[str, str]],
    db: Optional[ChatDatabase] = None,
    session_id: Optional[int] = None,
) -> bool:
    """Reads questions from input_path, solves them, and writes the solution to disk."""
    if not input_path.exists() or not input_path.is_file():
        print(f"\nError: File not found: {input_path}\n")
        return False

    try:
        raw_content = _read_text_file(input_path)
    except OSError as err:
        print(f"\nError reading file: {err}\n")
        return False

    question_text = raw_content.split(SOLUTION_MARKER, 1)[0].strip()
    if not question_text:
        print(f"\nError: File is empty: {input_path}\n")
        return False

    prompt = f"Answer the following question(s) from the file clearly:\n\n{question_text}"
    with _slow_notice(1.0):
        response, winning_provider = provider_manager.generate(prompt, history[-20:])
    if not response:
        print(f"\n{provider_manager.get_failure_summary()}\n")
        return False

    formatted = format_response(response)
    target_path = output_path if output_path is not None else input_path

    try:
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(f"{formatted}\n", encoding="utf-8")
        else:
            target_path.write_text(
                f"{question_text}{SOLUTION_MARKER}{formatted}\n", encoding="utf-8"
            )
    except OSError as err:
        print(f"\nError writing solution to {target_path}: {err}\n")
        return False

    if db is not None and session_id is not None:
        db.add_message(session_id, "user", prompt)
        db.add_message(session_id, "bot", response)
    history.append({"role": "user", "content": prompt})
    history.append({"role": "bot", "content": response})

    print(
        f"\nBot:\n\n{formatted}\n\nSolution written to: {target_path}\n"
        f"Current Provider: {winning_provider}\n"
    )
    return True


def _append_error_suggestion(
    error_file: Optional[Path],
    command: str,
    returncode: int,
    error_text: str,
    provider_manager: MultiProviderManager,
    show_in_terminal: bool = False,
) -> None:
    """Calls AI and logs the fix to error_file and/or prints it in the terminal."""
    append_error_entry(
        error_file,
        error_text or f"Command exited with status {returncode}",
        provider_manager,
        command=command,
        returncode=returncode,
        show_in_terminal=show_in_terminal,
    )


def watch_terminal(
    error_file: Optional[Path],
    provider_manager: MultiProviderManager,
    show_in_terminal: bool = False,
    live_suggestions: bool = True,
) -> str:
    """
    Runs a live watched terminal session.
    - On Linux/macOS: uses built-in PTY so `ssh username@ip`, `su`, `sudo`,
      `vim`, and `nano` work seamlessly.
    - On Windows: uses ConPTY (`pywinpty`) if installed (when live suggestions
      are off); otherwise uses the built-in subprocess watcher with live
      command/subcommand/path autocomplete.
    """
    if has_posix_pty() and sys.stdin.isatty() and not live_suggestions:
        return run_posix_pty_watch(
            error_file, provider_manager, show_in_terminal=show_in_terminal
        )
    if os.name == "nt" and has_winpty() and sys.stdin.isatty() and not live_suggestions:
        return run_windows_conpty_watch(
            error_file, provider_manager, show_in_terminal=show_in_terminal
        )

    return _watch_terminal_subprocess(
        error_file,
        provider_manager,
        show_in_terminal=show_in_terminal,
        live_suggestions=live_suggestions,
    )


_COMMON_SHELL_COMMANDS: Tuple[str, ...] = (
    # Windows cmd built-ins & Linux/Bash built-ins + common dev commands
    "alias", "apt", "apt-get", "assoc", "bg", "break", "call", "cat", "cd",
    "chat", "chcp", "chmod", "chown", "clang", "clear", "cls", "color", "copy",
    "cp", "curl", "date", "del", "df", "dir", "docker", "doskey", "du", "echo",
    "erase", "exit", "export", "fg", "find", "ftype", "g++", "gcc", "git",
    "goto", "grep", "head", "history", "hostname", "jobs", "kill", "less", "ls",
    "make", "md", "mkdir", "mklink", "more", "move", "mv", "nano", "node",
    "npm", "path", "pause", "pip", "pip3", "popd", "prompt", "ps", "pushd",
    "pwd", "python", "python3", "rd", "read", "ren", "rename", "rm", "rmdir",
    "scp", "set", "setlocal", "source", "ssh", "start", "su", "sudo",
    "systemctl", "tail", "tar", "time", "title", "touch", "type", "unalias",
    "unset", "unzip", "ver", "verify", "vim", "vol", "wget", "which", "whoami",
    "zip", "/quit",
)

_COMMON_SUBCOMMANDS: Dict[str, Tuple[str, ...]] = {
    "git": (
        "add", "branch", "checkout", "clone", "commit", "diff", "fetch",
        "init", "log", "merge", "pull", "push", "rebase", "reset", "restore",
        "revert", "rm", "show", "stash", "status", "switch", "tag",
    ),
    "pip": (
        "check", "config", "freeze", "help", "install", "list", "show",
        "uninstall", "wheel",
    ),
    "pip3": (
        "check", "config", "freeze", "help", "install", "list", "show",
        "uninstall", "wheel",
    ),
    "python": ("-c", "-m", "-V", "--version"),
    "python3": ("-c", "-m", "-V", "--version"),
    "npm": (
        "audit", "ci", "init", "install", "list", "outdated", "publish",
        "run", "start", "test", "uninstall", "update",
    ),
    "docker": (
        "build", "compose", "exec", "images", "inspect", "logs", "ps", "pull",
        "push", "rm", "rmi", "run", "start", "stop", "volume",
    ),
    "apt": (
        "autoremove", "full-upgrade", "install", "list", "purge", "remove",
        "search", "show", "update", "upgrade",
    ),
    "apt-get": (
        "autoremove", "clean", "dist-upgrade", "install", "purge", "remove",
        "update", "upgrade",
    ),
    "systemctl": (
        "disable", "enable", "is-active", "reload", "restart", "start",
        "status", "stop",
    ),
}


def _collect_system_commands() -> List[str]:
    """Collects available shell/PATH commands for live watch-mode autocomplete."""
    seen: Dict[str, str] = {cmd.lower(): cmd for cmd in _COMMON_SHELL_COMMANDS}
    path_env = os.environ.get("PATH", "")
    is_windows = os.name == "nt"
    win_exts = tuple(
        ext.strip().lower()
        for ext in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
        if ext.strip()
    )

    for raw_dir in path_env.split(os.pathsep):
        if not raw_dir:
            continue
        try:
            with os.scandir(raw_dir) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file():
                            continue
                        name = entry.name
                        if is_windows:
                            lower_name = name.lower()
                            for ext in win_exts:
                                if lower_name.endswith(ext) and len(name) > len(ext):
                                    cmd_name = name[: -len(ext)]
                                    seen.setdefault(cmd_name.lower(), cmd_name)
                                    break
                        else:
                            if os.access(entry.path, os.X_OK):
                                seen.setdefault(name.lower(), name)
                    except OSError:
                        continue
        except OSError:
            continue

    return sorted(seen.values(), key=lambda c: c.lower())


def _create_watch_completer(cwd_getter, commands: Optional[List[str]] = None):
    """Creates a prompt_toolkit Completer for local /watch commands and paths."""
    from prompt_toolkit.completion import Completer, Completion

    cmd_list = commands if commands is not None else _collect_system_commands()
    max_items = 25

    class _WatchCommandCompleter(Completer):
        def get_completions(self, document, complete_event):
            text = document.text_before_cursor
            stripped_left = text.lstrip()
            if not stripped_left:
                return

            # First token: suggest matching commands
            if " " not in stripped_left and "\t" not in stripped_left:
                needle = stripped_left.lower()
                exact_case: List[str] = []
                other_case: List[str] = []
                for cmd in cmd_list:
                    if cmd.lower().startswith(needle):
                        if cmd.startswith(stripped_left):
                            exact_case.append(cmd)
                        else:
                            other_case.append(cmd)
                matches = (exact_case + other_case)[:max_items]
                for cmd in matches:
                    yield Completion(cmd, start_position=-len(stripped_left))
                return

            # Argument position: suggest subcommands (when completing 2nd token)
            # and files/folders relative to current cwd
            last_space = max(text.rfind(" "), text.rfind("\t"))
            token = text[last_space + 1 :]
            if token and token[0] in ('"', "'"):
                token = token[1:]

            parts = stripped_left.split()
            ends_with_space = text[-1:] in (" ", "\t")
            is_second_token = (len(parts) == 1 and ends_with_space) or (
                len(parts) == 2 and not ends_with_space
            )
            sub_yielded = 0
            if is_second_token and "/" not in token and "\\" not in token:
                sub_candidates = _COMMON_SUBCOMMANDS.get(parts[0].lower(), ())
                sub_needle = token.lower()
                for sub in sub_candidates:
                    if sub.lower().startswith(sub_needle):
                        yield Completion(
                            sub,
                            start_position=-len(token),
                            display=sub,
                            display_meta="subcmd",
                        )
                        sub_yielded += 1
                        if sub_yielded >= max_items:
                            return

            sep = "/" if ("/" in token and "\\" not in token) else os.sep
            slash_idx = max(token.rfind("/"), token.rfind("\\"))
            if slash_idx >= 0:
                dir_part = token[: slash_idx + 1]
                name_prefix = token[slash_idx + 1 :]
                expanded_dir = Path(dir_part).expanduser()
                search_dir = expanded_dir if expanded_dir.is_absolute() else (cwd_getter() / expanded_dir)
            else:
                name_prefix = token
                search_dir = cwd_getter()

            prefix_lower = name_prefix.lower()
            show_hidden = name_prefix.startswith(".")
            dirs: List[str] = []
            files: List[str] = []
            try:
                with os.scandir(search_dir) as entries:
                    for entry in entries:
                        name = entry.name
                        if not show_hidden and name.startswith("."):
                            continue
                        if not name.lower().startswith(prefix_lower):
                            continue
                        try:
                            if entry.is_dir():
                                dirs.append(name)
                            else:
                                files.append(name)
                        except OSError:
                            continue
            except OSError:
                return

            dirs.sort(key=str.lower)
            files.sort(key=str.lower)
            combined = [(d, True) for d in dirs] + [(f, False) for f in files]
            remaining = max_items - sub_yielded
            if remaining <= 0:
                return
            for name, is_dir in combined[:remaining]:
                suffix = sep if is_dir else ""
                display_name = name + suffix
                yield Completion(
                    display_name,
                    start_position=-len(name_prefix),
                    display=display_name,
                    display_meta="dir" if is_dir else "file",
                )

    return _WatchCommandCompleter()


def _build_watch_prompt_reader(cwd_getter, live_suggestions: bool = True):
    """
    Returns an interactive prompt reader for local /watch mode.
    - live_suggestions=True: live command, subcommand, and path autocomplete dropdown.
    - live_suggestions=False: plain RAM-only history prompt with no dropdown.
    Falls back cleanly to input() on non-TTY pipes or if prompt_toolkit is absent.
    """
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.history import InMemoryHistory
            from prompt_toolkit.styles import Style

            mono_style = Style.from_dict({
                "completion-menu": "bg:#262626 #e4e4e4",
                "completion-menu.completion.current": "bg:#e4e4e4 #121212",
                "completion-menu.meta.completion": "bg:#262626 #9e9e9e",
                "completion-menu.meta.completion.current": "bg:#e4e4e4 #333333",
            })
            completer = _create_watch_completer(cwd_getter) if live_suggestions else None
            session = PromptSession(
                history=InMemoryHistory(),
                completer=completer,
                complete_while_typing=live_suggestions,
                style=mono_style,
            )
            return lambda prompt_text: session.prompt(prompt_text)
        except Exception:
            pass
    return input


def _watch_terminal_subprocess(
    error_file: Optional[Path],
    provider_manager: MultiProviderManager,
    show_in_terminal: bool = False,
    live_suggestions: bool = True,
) -> str:
    """
    Local subprocess watcher.
    Normal command output prints to the terminal as usual.
    When a command fails, the AI fix suggestion is shown in the terminal
    (if show_in_terminal=True) and/or written to error_file (if provided).
    """
    if error_file is not None:
        try:
            error_file.parent.mkdir(parents=True, exist_ok=True)
            if not error_file.exists():
                error_file.write_text("", encoding="utf-8")
        except OSError as err:
            print(f"\nError: Cannot open error suggestion file {error_file}: {err}\n")
            return "chat"

    cwd = Path.cwd()
    prompt_suffix = "> " if os.name == "nt" else "$ "
    read_watch_input = _build_watch_prompt_reader(
        lambda: cwd, live_suggestions=live_suggestions
    )

    while True:
        try:
            cmd_line = read_watch_input(f"{cwd}{prompt_suffix}").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return "quit"

        if not cmd_line:
            continue

        lower_cmd = cmd_line.lower()
        if lower_cmd in ("/quit", "quit"):
            return "quit"
        if lower_cmd == "chat":
            return "chat"

        # Handle persistent directory changes
        if lower_cmd == "cd" or lower_cmd.startswith("cd "):
            target = cmd_line[2:].strip().strip("\"'")
            new_dir = Path.home() if not target else Path(target).expanduser()
            if not new_dir.is_absolute():
                new_dir = (cwd / new_dir).resolve()
            if new_dir.exists() and new_dir.is_dir():
                cwd = new_dir
            else:
                err_msg = f"The system cannot find the path specified: {target}"
                print(err_msg)
                _append_error_suggestion(
                    error_file,
                    cmd_line,
                    1,
                    err_msg,
                    provider_manager,
                    show_in_terminal=show_in_terminal,
                )
            continue

        try:
            result = subprocess.run(
                cmd_line,
                shell=True,
                cwd=str(cwd),
                capture_output=True,
                text=True,
            )
        except Exception as err:
            err_msg = str(err)
            print(err_msg, file=sys.stderr)
            _append_error_suggestion(
                error_file,
                cmd_line,
                1,
                err_msg,
                provider_manager,
                show_in_terminal=show_in_terminal,
            )
            continue

        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)

        if result.returncode != 0:
            combined_error = (result.stderr or result.stdout or "").strip()
            _append_error_suggestion(
                error_file,
                cmd_line,
                result.returncode,
                combined_error,
                provider_manager,
                show_in_terminal=show_in_terminal,
            )


CODE_ONLY_PROMPT = (
    "Return ONLY raw, runnable source code that satisfies the request. "
    "Do not include markdown code fences (```), explanations, introductory text, "
    "or compile commands. Output code only."
)

SHELL_CMD_PROMPT = (
    "Return ONLY a single shell command for the specified OS and shell. "
    "Do not include markdown code fences (```), explanations, or extra text. "
    "Output the exact command only."
)


def _strip_code_fences(text: str) -> str:
    """Extracts inner content if an LLM wrapped output in markdown code fences."""
    cleaned = text.strip()
    match = re.search(r"```[a-zA-Z0-9_+\- ]*\n(.*?)```", cleaned, re.DOTALL)
    if match:
        return match.group(1).strip("\n")
    return cleaned.strip("`").strip()


def run_code_only_mode(prompt: str, provider_manager: MultiProviderManager) -> int:
    """Prints ONLY raw generated code to stdout (clean for redirection > file)."""
    response, _ = provider_manager.generate(
        prompt, [], silent=True, system_prompt=CODE_ONLY_PROMPT
    )
    if not response:
        print(provider_manager.get_failure_summary(), file=sys.stderr)
        return 1
    print(_strip_code_fences(response))
    return 0


def run_shell_command_mode(prompt: str, provider_manager: MultiProviderManager) -> int:
    """Generates a single shell command and prompts [E]xecute, [D]escribe, [A]bort."""
    shell_hint = os.environ.get("COMSPEC", "cmd.exe") if os.name == "nt" else os.environ.get("SHELL", "/bin/bash")
    full_prompt = f"OS: {sys.platform}\nShell: {shell_hint}\nTask: {prompt}"
    response, _ = provider_manager.generate(
        full_prompt, [], silent=True, system_prompt=SHELL_CMD_PROMPT
    )
    if not response:
        print(provider_manager.get_failure_summary(), file=sys.stderr)
        return 1

    command = _strip_code_fences(response).splitlines()[0].strip()
    if not command:
        print("Error: No command generated.", file=sys.stderr)
        return 1

    print(command)
    while True:
        try:
            choice = input("[E]xecute, [D]escribe, [A]bort: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            return 0

        if choice in ("e", "execute"):
            res = subprocess.run(command, shell=True)
            return res.returncode
        if choice in ("d", "describe"):
            desc_prompt = f"Briefly explain what this command does in 1-3 short lines:\n{command}"
            desc, _ = provider_manager.generate(desc_prompt, [], silent=True)
            print(format_response(desc) if desc else "Unable to describe command.")
            continue
        if choice in ("a", "abort", ""):
            return 0
        print("Please enter e, d, or a.")


def handle_web_search(
    query: str,
    provider_manager: MultiProviderManager,
    history: List[Dict[str, str]],
    db: Optional[ChatDatabase] = None,
    session_id: Optional[int] = None,
) -> bool:
    """Searches the web and answers using live search results with citations."""
    clean_query = query.strip()
    if not clean_query:
        print("\nUsage: /search <query>\n")
        return False

    with _slow_notice(1.0):
        context, results, _ = smart_web_search(
            clean_query, history=history, provider_manager=provider_manager, mode="search",
            max_results=6, max_pages=4,
        )
        if not results:
            print("\nWeb search unavailable or returned no results. Check your internet connection.\n")
            return False

        today = datetime.now().strftime("%Y-%m-%d")
        prompt = (
            f"Today's date is {today}. Give a direct, complete ChatGPT-style answer to the user's question "
            f"using the web results and relevant page content below. Synthesize the real facts clearly in "
            f"plain text — do NOT just list links or create a table unless explicitly asked. "
            f"Cite relevant sources inline using [1], [2], etc.\n\n"
            f"Question: {clean_query}\n\n"
            f"Web Sources:\n{context}"
        )
        response, winning_provider = provider_manager.generate(prompt, [])
    if not response:
        print(f"\n{provider_manager.get_failure_summary()}\n")
        return False

    formatted = format_response(response)
    footer = format_sources_footer(results)
    if db is not None and session_id is not None:
        db.add_message(session_id, "user", f"/search {clean_query}")
        db.add_message(session_id, "bot", response)
    history.append({"role": "user", "content": f"/search {clean_query}"})
    history.append({"role": "bot", "content": response})

    print(f"\nBot:\n\n{formatted}\n\n{footer}\n\nCurrent Provider: {winning_provider}\n")
    return True


def handle_deep_research(
    topic: str,
    provider_manager: MultiProviderManager,
    history: List[Dict[str, str]],
    db: Optional[ChatDatabase] = None,
    session_id: Optional[int] = None,
) -> bool:
    """Researches a topic across multiple web pages and returns a cited synthesis."""
    clean_topic = topic.strip()
    if not clean_topic:
        print("\nUsage: /research <topic>\n")
        return False

    with _slow_notice(1.0):
        context, results, _ = smart_web_search(
            clean_topic, history=history, provider_manager=provider_manager, mode="research",
            max_results=7, max_pages=5,
        )
        if not results:
            print("\nDeep research unavailable or returned no sources. Check your internet connection.\n")
            return False

        today = datetime.now().strftime("%Y-%m-%d")
        prompt = (
            f"Today's date is {today}. Perform a thorough, well-structured research answer on the topic below "
            f"using the multiple web sources provided. Include key facts, different angles/details, and a concise "
            f"takeaway. Cite sources inline using [1], [2], etc. Use plain text/bullets (tables only if asked).\n\n"
            f"Topic: {clean_topic}\n\n"
            f"Sources:\n{context}"
        )
        response, winning_provider = provider_manager.generate(prompt, [])
    if not response:
        print(f"\n{provider_manager.get_failure_summary()}\n")
        return False

    formatted = format_response(response)
    footer = format_sources_footer(results)
    if db is not None and session_id is not None:
        db.add_message(session_id, "user", f"/research {clean_topic}")
        db.add_message(session_id, "bot", response)
    history.append({"role": "user", "content": f"/research {clean_topic}"})
    history.append({"role": "bot", "content": response})

    print(f"\nBot:\n\n{formatted}\n\n{footer}\n\nCurrent Provider: {winning_provider}\n")
    return True


def handle_summarize_conversation(
    provider_manager: MultiProviderManager,
    history: List[Dict[str, str]],
    extra_text: str = "",
) -> bool:
    """Summarizes the current conversation (or pasted text passed after /summarize)."""
    if extra_text.strip():
        source_text = extra_text.strip()
        label = "text"
    else:
        if not history:
            print("\nNo conversation history to summarize yet.\n")
            return False
        lines = []
        for msg in history:
            role = "You" if msg.get("role") == "user" else "Bot"
            lines.append(f"{role}: {msg.get('content', '').strip()}")
        joined = "\n\n".join(lines)
        # Keep within safe token budget while retaining the most recent context
        if len(joined) > 12000:
            joined = "...[earlier messages trimmed]...\n\n" + joined[-12000:]
        source_text = joined
        label = "conversation"

    prompt = (
        f"Summarize the following {label} clearly using short bullet points. "
        f"Capture the main topics, key answers/conclusions, and any open items.\n\n"
        f"{source_text}"
    )
    with _slow_notice(1.0):
        response, winning_provider = provider_manager.generate(prompt, [])
    if not response:
        print(f"\n{provider_manager.get_failure_summary()}\n")
        return False

    formatted = format_response(response)
    print(f"\nBot:\n\n{formatted}\n\nCurrent Provider: {winning_provider}\n")
    return True


def _cleanup_ephemeral_state(
    history: List[Dict[str, str]],
    session_env_keys: Set[str],
    persist: bool,
) -> None:
    """Clears in-memory session state and any local traces on exit."""
    history.clear()
    if not persist:
        for var in list(session_env_keys):
            os.environ.pop(var, None)
        session_env_keys.clear()
        cleanup_local_data()


def _configure_stdio_encoding() -> None:
    """Prevents UnicodeEncodeError on Linux terminals running C/POSIX locale."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except Exception:
                pass


def _run_provider_selection(
    provider_manager: MultiProviderManager,
    persist: bool,
    session_env_keys: Set[str],
) -> bool:
    """
    Startup provider selection step.
    - Groq / OpenRouter: prompts for API key and activates it.
    - Ollama: notifies that it is still in development and returns to selection.
    Returns True to continue into the launcher/chat, False to exit.
    """
    while True:
        try:
            choice = show_provider_select_menu(APP_NAME, APP_VERSION)
        except Exception:
            return True

        if choice is None:
            return False

        if choice == "ollama":
            print("\nOllama is still in development.\n")
            try:
                input("Press Enter to choose another provider...")
            except (KeyboardInterrupt, EOFError):
                return False
            continue

        label = "Groq" if choice == "groq" else "OpenRouter"
        key_hint = "gsk_..." if choice == "groq" else "sk-or-..."
        url_hint = "https://console.groq.com/keys" if choice == "groq" else "https://openrouter.ai/keys"

        print(f"\nSelected provider: {label}")
        print(f"Get a key at: {url_hint}")
        while True:
            try:
                user_key = input(f"Enter {label} API key ({key_hint}) [required, Ctrl+C to cancel]: ").strip()
            except (KeyboardInterrupt, EOFError):
                print()
                return False

            if not user_key or len(user_key) < 15:
                print(f"\nA valid {label} API key is required before continuing (minimum 15 characters).\n")
                continue

            msg = _save_and_activate_key(
                choice, user_key, provider_manager, persist=persist, session_env_keys=session_env_keys
            )
            print(f"\n{msg}\n")
            return True


def _run_configure_flow(
    provider_manager: MultiProviderManager,
    persist: bool,
    session_env_keys: Set[str],
) -> None:
    """Interactive Ollama-style configure submenu for provider, model, and key."""
    env_map = {
        "groq": "GROQ_MODEL",
        "openrouter": "OPENROUTER_MODEL",
        "ollama": "OLLAMA_MODEL",
    }
    while True:
        active = provider_manager.get_current_provider()
        current_model = getattr(active, "model", "unknown")
        choice = show_configure_menu(APP_NAME, APP_VERSION, active.display_name, current_model)
        if choice in (None, "back"):
            return
        if choice == "ollama":
            print("\nOllama is still in development.\n")
            try:
                input("Press Enter to continue...")
            except (KeyboardInterrupt, EOFError):
                return
            continue
        if choice in ("groq", "openrouter"):
            _, msg = provider_manager.set_provider(choice)
            print(f"\n{msg}\n")
            continue
        if choice == "model":
            new_model = input(f"Enter model for {active.display_name} (current: {current_model}): ").strip()
            if new_model:
                env_key = env_map.get(active.name)
                if env_key:
                    save_api_key_to_env(env_key, new_model, persist=persist)
                    if not persist:
                        session_env_keys.add(env_key)
                    active.refresh_config()
                print(f"\nSwitched {active.display_name} model to: {new_model}\n")
            continue
        if choice == "key":
            new_key = input("Enter API Key (Groq 'gsk_...' or OpenRouter 'sk-or-...'): ").strip()
            if new_key:
                msg = apply_and_save_key(
                    new_key, provider_manager, persist=persist, session_env_keys=session_env_keys
                )
                print(f"\n{msg}\n")


def _start_watch_flow(
    provider_manager: MultiProviderManager,
    preset_file: Optional[Path] = None,
) -> str:
    """
    Interactive setup flow for watch mode:
    1. Choose where to show error fixes: terminal itself or .txt document
       (skipped if a .txt file path was already passed via `/watch <path>`).
    2. Choose whether live command suggestions are ON or OFF.
    3. If .txt mode and no file path yet, prompt for the .txt file path.
    Returns 'quit', 'chat', or 'cancel'.
    """
    if preset_file is not None:
        mode = "file"
        watch_path: Optional[Path] = preset_file
    else:
        mode = show_watch_mode_menu(APP_NAME, APP_VERSION)
        if mode is None:
            return "cancel"
        watch_path = None

    mode_label = (
        "Error fix in terminal"
        if mode == "terminal"
        else "Error fix in .txt document"
    )
    live_suggestions = show_watch_suggestions_menu(APP_NAME, APP_VERSION, mode_label)
    if live_suggestions is None:
        return "cancel"

    if mode == "file" and watch_path is None:
        try:
            raw_watch = input(
                "Enter error suggestion .txt file path (or press Enter to go back): "
            ).strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return "cancel"
        watch_path, _ = _parse_file_args(raw_watch)
        if watch_path is None:
            return "cancel"

    return watch_terminal(
        watch_path,
        provider_manager,
        show_in_terminal=(mode == "terminal"),
        live_suggestions=live_suggestions,
    )


def _run_pc_health_flow() -> bool:
    """
    Runs the PC Health submenu:
    - PC Health summary (OS, CPU, RAM, disk, uptime, battery)
    - Resource Usage Analyzer (top RAM/CPU processes & insights)
    Returns False if the user interrupted with Ctrl+C/EOF, True otherwise.
    """
    while True:
        choice = show_pc_health_menu(APP_NAME, APP_VERSION)
        if choice in (None, "back"):
            return True
        if choice == "summary":
            print(f"\n{get_pc_health_report()}\n")
        elif choice == "analyzer":
            print(f"\n{get_resource_usage_report()}\n")
        try:
            input("Press Enter to return to PC Health menu...")
        except (KeyboardInterrupt, EOFError):
            return False


def _run_file_manager_flow(provider_manager: MultiProviderManager) -> bool:
    """
    Natural-language File System Control mode.
    Users simply describe what they want in plain English; the AI understands
    the request, announces the action, and performs it safely.
    Returns False if interrupted with Ctrl+C/EOF, True otherwise.
    """
    print(f"\n{APP_NAME} {APP_VERSION} — File System Control")
    print("Type what you want to do in plain English (type 'back' to return):\n")
    while True:
        try:
            request = input("Files> ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return False

        if not request:
            continue
        if request.lower() in ("back", "exit", "menu", "/back"):
            return True
        if request.lower() in ("/quit", "quit"):
            return False

        with _slow_notice(1.0):
            handled, msg = try_handle_fs_request(
                request, provider_manager, force_parse=True
            )
        if handled and msg is not None:
            print(f"\nAI: {msg}\n")
        else:
            print(
                "\nAI: I could not understand that file request. "
                "Try e.g. 'Create a folder called Projects on Desktop' "
                "or 'Organize my downloads'.\n"
            )


def _run_project_agent_flow(
    provider_manager: MultiProviderManager,
    preset_path: Optional[Path] = None,
) -> bool:
    """
    Interactive AI Project Coding Assistant loop.
    Supports natural-language inspection, code generation, multi-file editing,
    diff preview with approval, file deletion with approval, explanations,
    VS Code launching, and running tests.
    """
    if preset_path is not None:
        project_dir = preset_path
    else:
        try:
            raw_dir = input(
                "Enter project folder path (or press Enter for current directory): "
            ).strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return False
        project_dir = fs_resolve_path(raw_dir) if raw_dir else Path.cwd()

    if not project_dir.exists() or not project_dir.is_dir():
        print(f"\nError: Project folder not found: {project_dir}\n")
        return True

    print(f"\n{APP_NAME} {APP_VERSION} — Project Coding Assistant")
    print(f"Project: {project_dir}")
    print("Describe what to build, edit, fix, explain, or test (type 'back' to return):\n")

    while True:
        try:
            request = input("Project> ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return False

        if not request:
            continue
        if request.lower() in ("back", "exit", "menu", "/back"):
            return True
        if request.lower() in ("/quit", "quit"):
            return False

        _, reply = handle_project_request(request, project_dir, provider_manager)
        if reply:
            print(f"\nAI: {reply}\n")


def _run_gui_control_flow(provider_manager: MultiProviderManager) -> bool:
    """
    Interactive mouse/keyboard GUI control loop for VS Code.
    Always previews planned actions, asks [y/N] approval, and keeps
    PyAutoGUI FailSafe enabled (move mouse to top-left corner to abort).
    """
    print(f"\n{APP_NAME} {APP_VERSION} — VS Code GUI Control")
    if not has_pyautogui():
        print("Note: 'pyautogui' is not installed yet.")
        print("Install it with: python -m pip install pyautogui\n")
    print("Describe what to do in VS Code (type 'back' to return).")
    print("Safety: move mouse to the top-left corner anytime to abort.\n")

    while True:
        try:
            request = input("GUI> ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return False

        if not request:
            continue
        if request.lower() in ("back", "exit", "menu", "/back"):
            return True
        if request.lower() in ("/quit", "quit"):
            return False

        _, reply = handle_gui_request(request, provider_manager, project_dir=Path.cwd())
        if reply:
            print(f"\nAI: {reply}\n")


def _run_interactive_launcher(
    provider_manager: MultiProviderManager,
    history: List[Dict[str, str]],
    db: Optional[ChatDatabase],
    session_id: Optional[int],
    persist: bool,
    session_env_keys: Set[str],
) -> bool:
    """
    Runs the Ollama-style startup launcher menu.
    Returns True to enter interactive chat mode, False to exit cleanly.
    """
    while True:
        active = provider_manager.get_current_provider()
        model_name = getattr(active, "model", "")
        provider_label = f"{active.display_name} · {model_name}" if model_name else active.display_name
        try:
            action = show_main_menu(APP_NAME, APP_VERSION, provider_label)
        except Exception:
            # Fallback safely if terminal does not support prompt_toolkit Application
            return True

        if action is None:
            return False
        if action == "chat":
            return True
        if action == "configure":
            _run_configure_flow(provider_manager, persist, session_env_keys)
            continue
        if action == "file":
            raw_arg = input("Enter text file path (or press Enter to go back): ").strip()
            in_path, out_path = _parse_file_args(raw_arg)
            if in_path is not None:
                solve_text_file(in_path, out_path, provider_manager, history, db=db, session_id=session_id)
                input("Press Enter to return to menu...")
            continue
        if action == "watch":
            result = _start_watch_flow(provider_manager)
            if result == "quit":
                return False
            continue
        if action == "health":
            if not _run_pc_health_flow():
                return False
            continue
        if action == "files":
            if not _run_file_manager_flow(provider_manager):
                return False
            continue
        if action == "project":
            if not _run_project_agent_flow(provider_manager):
                return False
            continue
        if action == "gui":
            if not _run_gui_control_flow(provider_manager):
                return False
            continue


def main():
    _configure_stdio_encoding()
    args = sys.argv[1:]
    if "--version" in args or "-v" in args:
        print(f"{APP_NAME} {APP_VERSION}")
        return
    if "--health" in args:
        print(get_pc_health_report())
        return
    if "--analyze" in args or "--health-analyze" in args:
        print(get_resource_usage_report())
        return
    if "--help" in args or "-h" in args:
        print("Usage: chatbot [-c|--code <prompt>] [-s|--shell <prompt>] [--save] [--health] [--analyze]")
        print("               [--file <input.txt> [output.txt]] [--watch <errors.txt>] [--version] [--help]\n")
        print("Modes:")
        print("  -c, --code <prompt>    Output raw code only (safe for > file.c)")
        print("  -s, --shell <prompt>   Generate a shell command and prompt [E]xecute, [D]escribe, [A]bort")
        print("  --file <path>          Solve questions in a text file and write the solution back")
        print("  --watch <path>         Run watched terminal mode and log AI fixes only to <path>")
        print("  --health               Show a cross-platform PC health report (CPU, RAM, disk, battery)")
        print("  --save                 Persist chat history and API keys to ~/.terminal_ai_chatbot")
        print("\nBy default, conversations and session details are kept in memory only")
        print("and cleared automatically when the terminal closes.")
        return

    # Extract optional -c/--code or -s/--shell one-shot mode
    code_mode = False
    shell_mode = False
    prompt_parts: List[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-c", "--code"):
            code_mode = True
            i += 1
        elif tok in ("-s", "--shell"):
            shell_mode = True
            i += 1
        elif tok in ("--file", "--watch"):
            # Skip flag and its path argument(s) when collecting prompt words
            i += 2
            if tok == "--file" and i < len(args) and not args[i].startswith("-"):
                i += 1
        elif tok == "--save":
            i += 1
        else:
            prompt_parts.append(tok)
            i += 1

    # Extract optional CLI --file <input> [output]
    cli_file_args: Optional[Tuple[Path, Optional[Path]]] = None
    if "--file" in args:
        idx = args.index("--file")
        file_tokens = [a for a in args[idx + 1 :] if not a.startswith("-")]
        if not file_tokens:
            print("Error: --file requires a text file path.")
            return
        in_p = Path(file_tokens[0].strip("\"'")).expanduser()
        out_p = Path(file_tokens[1].strip("\"'")).expanduser() if len(file_tokens) > 1 else None
        cli_file_args = (in_p, out_p)

    # Extract optional CLI --watch <errors.txt>
    cli_watch_path: Optional[Path] = None
    if "--watch" in args:
        idx = args.index("--watch")
        watch_tokens = [a for a in args[idx + 1 :] if not a.startswith("-")]
        if not watch_tokens:
            print("Error: --watch requires a text file path.")
            return
        cli_watch_path = Path(watch_tokens[0].strip("\"'")).expanduser()

    persist = "--save" in args
    history: List[Dict[str, str]] = []
    session_env_keys: Set[str] = set()
    cleaned_up = False

    def run_cleanup(*_args):
        nonlocal cleaned_up
        if not cleaned_up:
            cleaned_up = True
            _cleanup_ephemeral_state(history, session_env_keys, persist)

    # Ensure cleanup happens on normal exit, signals, or abrupt terminal close
    atexit.register(run_cleanup)
    for sig_name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, lambda *_a: (run_cleanup(), sys.exit(0)))
            except (OSError, ValueError):
                pass

    if persist:
        init_global_env()

    reload_env_vars()
    provider_manager = MultiProviderManager()
    is_interactive_launch = (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and not (code_mode or shell_mode or cli_file_args is not None or cli_watch_path is not None)
    )
    if not is_interactive_launch:
        ensure_api_keys(provider_manager, persist=persist, session_env_keys=session_env_keys)

    db = None
    session_id = None
    if persist:
        db = ChatDatabase()
        session_id, _ = db.get_or_create_active_session()
        raw_history = db.get_session_messages(session_id)
        history = [{"role": m["role"], "content": m["content"]} for m in raw_history]

    read_prompt = _build_prompt_reader()
    # In-memory multi-session store (used when --save is not enabled)
    mem_sessions: Dict[int, Dict[str, object]] = {
        1: {"title": "General Chat", "messages": history}
    }
    mem_next_id = 2
    mem_active_id = 1

    try:
        if code_mode or shell_mode:
            prompt_text = " ".join(prompt_parts).strip()
            if not prompt_text:
                flag = "-c/--code" if code_mode else "-s/--shell"
                print(f"Error: {flag} requires a prompt.", file=sys.stderr)
                return
            if code_mode:
                rc = run_code_only_mode(prompt_text, provider_manager)
            else:
                rc = run_shell_command_mode(prompt_text, provider_manager)
            if rc != 0:
                run_cleanup()
                sys.exit(rc)
            return

        if cli_file_args is not None:
            solve_text_file(
                cli_file_args[0],
                cli_file_args[1],
                provider_manager,
                history,
                db=db,
                session_id=session_id,
            )
            return

        if cli_watch_path is not None:
            action = watch_terminal(cli_watch_path, provider_manager)
            if action == "quit":
                return

        if sys.stdin.isatty() and sys.stdout.isatty():
            if not _run_provider_selection(provider_manager, persist, session_env_keys):
                return
            enter_chat = _run_interactive_launcher(
                provider_manager, history, db, session_id, persist, session_env_keys
            )
            if not enter_chat:
                return

        print_startup_header(provider_manager, persist=persist)

        while True:
            try:
                user_input = read_prompt("You: ").strip()

                if not user_input:
                    continue

                cmd = user_input.lower()

                if cmd in ("/quit", "quit", ":q"):
                    break

                if cmd in ("/exit", "exit"):
                    action = _start_watch_flow(provider_manager)
                    if action == "cancel":
                        break
                    if action == "quit":
                        break
                    continue

                if cmd == "/watch" or cmd.startswith("/watch "):
                    raw_watch = user_input[6:].strip()
                    preset_path: Optional[Path] = None
                    if raw_watch:
                        preset_path, _ = _parse_file_args(raw_watch)
                    action = _start_watch_flow(provider_manager, preset_file=preset_path)
                    if action == "quit":
                        break
                    continue

                if cmd in ("/help", "/?"):
                    print_help(persist=persist)
                    continue

                if cmd == "/new" or cmd.startswith("/new "):
                    title = user_input[4:].strip() or None
                    if db is not None:
                        session_id, new_title = db.create_session(title=title)
                        history = []
                        print(f"\nStarted new conversation [{session_id}]: {new_title}\n")
                    else:
                        new_title = title or f"Chat {mem_next_id}"
                        history = []
                        mem_sessions[mem_next_id] = {"title": new_title, "messages": history}
                        mem_active_id = mem_next_id
                        mem_next_id += 1
                        print(f"\nStarted new conversation [{mem_active_id}]: {new_title}\n")
                    continue

                if cmd == "/sessions":
                    if db is not None:
                        rows = db.list_sessions()
                        print("\nConversations (Persistent --save):")
                        for r in rows:
                            mark = "*" if r["id"] == session_id else " "
                            print(f" {mark} [{r['id']}] {r['title']} ({r['message_count']} msgs)")
                        print()
                    else:
                        print("\nConversations (Session RAM - clears on exit):")
                        for sid, sdata in mem_sessions.items():
                            mark = "*" if sid == mem_active_id else " "
                            msgs = sdata["messages"]
                            count = len(msgs) if isinstance(msgs, list) else 0
                            print(f" {mark} [{sid}] {sdata['title']} ({count} msgs)")
                        print()
                    continue

                if cmd.startswith("/switch "):
                    raw_id = user_input.split(maxsplit=1)[1].strip()
                    if not raw_id.isdigit():
                        print("\nUsage: /switch <id>  (see IDs with /sessions)\n")
                        continue
                    target_id = int(raw_id)
                    if db is not None:
                        if not db.session_exists(target_id):
                            print(f"\nConversation [{target_id}] not found.\n")
                            continue
                        session_id = target_id
                        raw_history = db.get_session_messages(session_id)
                        history = [{"role": m["role"], "content": m["content"]} for m in raw_history]
                        print(f"\nSwitched to [{session_id}]: {db.get_session_title(session_id)}\n")
                    else:
                        if target_id not in mem_sessions:
                            print(f"\nConversation [{target_id}] not found.\n")
                            continue
                        mem_active_id = target_id
                        sdata = mem_sessions[target_id]
                        history = sdata["messages"]  # type: ignore[assignment]
                        print(f"\nSwitched to [{target_id}]: {sdata['title']}\n")
                    continue

                if cmd in ("/model", "/models") or cmd.startswith(("/model ", "/models ")):
                    active = provider_manager.get_current_provider()
                    new_model = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    env_map = {
                        "groq": "GROQ_MODEL",
                        "openrouter": "OPENROUTER_MODEL",
                        "ollama": "OLLAMA_MODEL",
                    }
                    if not new_model:
                        current_model = getattr(active, "model", "unknown")
                        print(f"\nCurrent Provider: {active.display_name}")
                        print(f"Current Model: {current_model}")
                        print("Change with: /model <model_name>\n")
                    else:
                        env_key = env_map.get(active.name)
                        if env_key:
                            save_api_key_to_env(env_key, new_model, persist=persist)
                            if not persist:
                                session_env_keys.add(env_key)
                            active.refresh_config()
                        print(f"\nSwitched {active.display_name} model to: {new_model}\n")
                    continue

                if cmd == "/provider":
                    active = provider_manager.get_current_provider()
                    model_info = getattr(active, "model", "")
                    print(
                        f"\nCurrent Provider: {active.display_name}"
                        + (f" (Model: {model_info})\n" if model_info else "\n")
                    )
                    continue

                if cmd == "/showproviders":
                    print(f"\n{provider_manager.show_providers()}\n")
                    continue

                if cmd == "/groq":
                    _, msg = provider_manager.set_provider("groq")
                    print(f"\n{msg}\n")
                    continue

                if cmd == "/openrouter":
                    _, msg = provider_manager.set_provider("openrouter")
                    print(f"\n{msg}\n")
                    continue

                if cmd == "/ollama":
                    _, msg = provider_manager.set_provider("ollama")
                    print(f"\n{msg}\n")
                    continue

                if cmd in ("/search", "/web") or cmd.startswith(("/search ", "/web ")):
                    query = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not query:
                        query = input("Enter web search query (or press Enter to cancel): ").strip()
                    if query:
                        handle_web_search(query, provider_manager, history, db=db, session_id=session_id)
                    continue

                if cmd == "/research" or cmd.startswith("/research "):
                    topic = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not topic:
                        topic = input("Enter research topic (or press Enter to cancel): ").strip()
                    if topic:
                        handle_deep_research(topic, provider_manager, history, db=db, session_id=session_id)
                    continue

                if cmd in ("/summarize", "/summary") or cmd.startswith(("/summarize ", "/summary ")):
                    extra = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    handle_summarize_conversation(provider_manager, history, extra_text=extra)
                    continue

                if cmd in ("/health", "/pchealth") or cmd.startswith("/health "):
                    sub_arg = user_input.split(maxsplit=1)[1].strip().lower() if " " in user_input else ""
                    if sub_arg in ("analyze", "analyzer", "resources", "usage", "top"):
                        print(f"\n{get_resource_usage_report()}\n")
                    else:
                        print(f"\n{get_pc_health_report()}\n")
                    continue

                if cmd in ("/fs", "/files"):
                    _run_file_manager_flow(provider_manager)
                    continue

                if cmd == "/gui":
                    _run_gui_control_flow(provider_manager)
                    continue

                if cmd == "/project" or cmd.startswith("/project "):
                    raw_proj = user_input[8:].strip()
                    preset = fs_resolve_path(raw_proj) if raw_proj else None
                    _run_project_agent_flow(provider_manager, preset_path=preset)
                    continue

                if cmd in ("/analyze", "/resources"):
                    print(f"\n{get_resource_usage_report()}\n")
                    continue

                if cmd == "/file" or cmd.startswith("/file "):
                    raw_arg = user_input[5:].strip()
                    if not raw_arg:
                        raw_arg = input("Enter text file path (or press Enter to cancel): ").strip()
                    in_path, out_path = _parse_file_args(raw_arg)
                    if in_path is None:
                        continue
                    solve_text_file(
                        in_path,
                        out_path,
                        provider_manager,
                        history,
                        db=db,
                        session_id=session_id,
                    )
                    continue

                if cmd == "/key":
                    active_p = provider_manager.get_current_provider()
                    masked = (
                        active_p.api_key[:8] + "..." + active_p.api_key[-4:]
                        if getattr(active_p, "api_key", None)
                        else "Not configured"
                    )
                    print(f"\nCurrent Provider: {active_p.display_name}")
                    print(f"Current Key: {masked}")
                    print("Get a free Groq key at: https://console.groq.com/keys\n")
                    new_key = input("Enter new API Key (or press Enter to cancel): ").strip()
                    if new_key:
                        msg = apply_and_save_key(
                            new_key,
                            provider_manager,
                            persist=persist,
                            session_env_keys=session_env_keys,
                        )
                        print(f"\n{msg}\n")
                    continue

                if cmd.startswith("/key "):
                    new_key = user_input.split(maxsplit=1)[1].strip()
                    msg = apply_and_save_key(
                        new_key,
                        provider_manager,
                        persist=persist,
                        session_env_keys=session_env_keys,
                    )
                    print(f"\n{msg}\n")
                    continue

                if cmd.startswith("/setkey"):
                    parts = user_input.split()
                    if len(parts) == 3:
                        target = parts[1].lower()
                        val = parts[2].strip()
                        if target in ("groq", "openrouter") and len(val) >= 15:
                            msg = _save_and_activate_key(
                                target,
                                val,
                                provider_manager,
                                persist=persist,
                                session_env_keys=session_env_keys,
                            )
                            print(f"\n{msg}\n")
                            continue
                    print("\nUsage: /setkey groq <key>  or  /setkey openrouter <key>\n")
                    continue

                if cmd in ("/clear", "clear"):
                    if db is not None and session_id is not None:
                        db.clear_session_messages(session_id)
                    history.clear()
                    print("\n[Chat history cleared]\n")
                    continue

                # Natural-language file system control (asks confirmation for delete/organize)
                fs_handled, fs_msg = try_handle_fs_request(user_input, provider_manager)
                if fs_handled and fs_msg is not None:
                    print(f"\nAI: {fs_msg}\n")
                    if db is not None and session_id is not None:
                        db.add_message(session_id, "user", user_input)
                        db.add_message(session_id, "bot", fs_msg)
                    history.append({"role": "user", "content": user_input})
                    history.append({"role": "bot", "content": fs_msg})
                    continue

                # Show waiting message only if preparing the answer takes > 1 second
                with _slow_notice(1.0):
                    # Fast direct live weather lookup (avoids vague search-link tables)
                    weather_loc = extract_weather_location(user_input)
                    if weather_loc:
                        live_weather = fetch_live_weather(weather_loc)
                        if live_weather:
                            if db is not None and session_id is not None:
                                db.add_message(session_id, "user", user_input)
                                db.add_message(session_id, "bot", live_weather)
                            history.append({"role": "user", "content": user_input})
                            history.append({"role": "bot", "content": live_weather})
                            print(f"\nBot:\n\n{live_weather}\n\nCurrent Provider: Open-Meteo (Live Weather)\n")
                            continue

                    # Automatic ChatGPT-style web search / deep research with query rewriting & parallel fetch
                    web_intent = detect_web_intent(user_input)
                    sources_results: List[Dict[str, str]] = []
                    prompt_to_send = user_input
                    today = datetime.now().strftime("%Y-%m-%d")
                    if web_intent == "research":
                        context, sources_results, _ = smart_web_search(
                            user_input, history=history[-6:], provider_manager=provider_manager,
                            mode="research", max_results=7, max_pages=5,
                        )
                        if sources_results:
                            prompt_to_send = (
                                f"Today's date is {today}. Answer the user's request thoroughly like ChatGPT using "
                                f"these multiple web sources. Give a direct answer first, use plain paragraphs/bullets "
                                f"(not tables unless asked), and cite sources inline using [1], [2], etc.\n\n"
                                f"Request: {user_input}\n\n"
                                f"Sources:\n{context}"
                            )
                    elif web_intent == "search":
                        context, sources_results, _ = smart_web_search(
                            user_input, history=history[-6:], provider_manager=provider_manager,
                            mode="search", max_results=6, max_pages=4,
                        )
                        if sources_results:
                            prompt_to_send = (
                                f"Today's date is {today}. Give a direct, complete ChatGPT-style answer to the user's "
                                f"question using the web results and relevant page content below. Synthesize the real "
                                f"facts clearly in plain text — do NOT just list links or say the results only contain links, "
                                f"and do NOT create a table unless explicitly asked. Cite sources inline using [1], [2], etc.\n\n"
                                f"Question: {user_input}\n\n"
                                f"Web Sources:\n{context}"
                            )

                    response, winning_provider = provider_manager.generate(prompt_to_send, history[-20:])

                if response:
                    if db is not None and session_id is not None:
                        db.add_message(session_id, "user", user_input)
                        db.add_message(session_id, "bot", response)
                    history.append({"role": "user", "content": user_input})
                    history.append({"role": "bot", "content": response})

                    formatted = format_response(response)
                    sources_footer = format_sources_footer(sources_results)
                    if sources_footer:
                        print(f"\nBot:\n\n{formatted}\n\n{sources_footer}\n\nCurrent Provider: {winning_provider}\n")
                    else:
                        print(f"\nBot:\n\n{formatted}\n\nCurrent Provider: {winning_provider}\n")
                else:
                    print(f"\n{provider_manager.get_failure_summary()}\n")

            except (KeyboardInterrupt, EOFError):
                print()
                break
            except Exception as err:
                print(f"\nError: {err}\n")
    finally:
        run_cleanup()


if __name__ == "__main__":
    main()
