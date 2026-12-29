#!/usr/bin/env python3
"""
Simple Terminal AI Chatbot
A minimalist terminal chatbot with multi-provider automatic fallback
(Groq -> OpenRouter -> Ollama) and automatic session cleanup on exit.
"""

import atexit
from datetime import datetime
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from config import (
    APP_NAME,
    APP_VERSION,
    cleanup_local_data,
    init_global_env,
    save_api_key_to_env,
)
from database import ChatDatabase
from formatter import format_response
from providers import MultiProviderManager, reload_env_vars


def print_help(persist: bool = False):
    """Prints list of supported commands."""
    mode_note = "Persistent (--save)" if persist else "Auto-Clear (clears on exit)"
    print(f"""
Commands ({mode_note}):
  /key            - View or update your AI API key
  /file <path>    - Read question from text file and write solution to it
  /watch <path>   - Watched terminal mode (writes error fixes only to <path>)
  /provider       - Display current active provider
  /showproviders  - Show all providers, status, and priority
  /groq           - Switch to Groq (Primary)
  /openrouter     - Switch to OpenRouter (Secondary)
  /ollama         - Switch to Ollama (Fallback)
  /clear          - Clear current conversation history
  /help           - Show this help message
  /exit           - Enter watched terminal mode (or press Enter to exit)
  /quit           - Exit the chatbot completely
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
    error_file: Path,
    command: str,
    returncode: int,
    error_text: str,
    provider_manager: MultiProviderManager,
) -> None:
    """Calls AI silently and appends the error and fix suggestion only to error_file."""
    trimmed_error = error_text.strip() or f"Command exited with status {returncode}"
    prompt = (
        "A terminal command failed. Give a concise, direct fix (1-4 lines or the exact corrected command).\n"
        f"OS: {sys.platform}\n"
        f"Command: {command}\n"
        f"Exit Code: {returncode}\n"
        f"Error Output:\n{trimmed_error[:2000]}"
    )

    response, _ = provider_manager.generate(prompt, [], silent=True)
    if response:
        suggestion = format_response(response)
    else:
        suggestion = "Unable to generate AI suggestion (no AI provider available)."

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = (
        "------------------------------------------------------------\n"
        f"Time: {timestamp}\n"
        f"Command: {command}\n"
        f"Exit Code: {returncode}\n\n"
        f"Error:\n{trimmed_error}\n\n"
        f"Suggested Fix:\n{suggestion}\n"
        "------------------------------------------------------------\n\n"
    )
    try:
        error_file.parent.mkdir(parents=True, exist_ok=True)
        with open(error_file, "a", encoding="utf-8") as f:
            f.write(entry)
    except OSError:
        pass


def watch_terminal(
    error_file: Path,
    provider_manager: MultiProviderManager,
) -> str:
    """
    Runs a live watched terminal session.
    Normal command output prints to the terminal as usual.
    When a command fails, the AI fix suggestion is written ONLY to error_file
    (nothing from the AI is printed in the terminal).
    Returns 'chat' to return to You: mode, or 'quit' to exit completely.
    """
    try:
        error_file.parent.mkdir(parents=True, exist_ok=True)
        if not error_file.exists():
            error_file.write_text("", encoding="utf-8")
    except OSError as err:
        print(f"\nError: Cannot open error suggestion file {error_file}: {err}\n")
        return "chat"

    cwd = Path.cwd()
    prompt_suffix = "> " if os.name == "nt" else "$ "

    while True:
        try:
            cmd_line = input(f"{cwd}{prompt_suffix}").strip()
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
                _append_error_suggestion(error_file, cmd_line, 1, err_msg, provider_manager)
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
            _append_error_suggestion(error_file, cmd_line, 1, err_msg, provider_manager)
            continue

        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)

        if result.returncode != 0:
            combined_error = (result.stderr or result.stdout or "").strip()
            _append_error_suggestion(
                error_file, cmd_line, result.returncode, combined_error, provider_manager
            )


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


def main():
    args = sys.argv[1:]
    if "--version" in args or "-v" in args:
        print(f"{APP_NAME} {APP_VERSION}")
        return
    if "--help" in args or "-h" in args:
        print("Usage: chatbot [--save] [--file <input.txt> [output.txt]] [--watch <errors.txt>] [--version] [--help]\n")
        print("By default, conversations and session details are kept in memory only")
        print("and cleared automatically when the terminal closes.")
        print("Pass --save to persist chat history and API keys to ~/.terminal_ai_chatbot.")
        print("Pass --file <path> to solve questions in a text file and write the solution back.")
        print("Pass --watch <path> to run watched terminal mode and log AI fixes only to <path>.")
        return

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
    ensure_api_keys(provider_manager, persist=persist, session_env_keys=session_env_keys)

    db = None
    session_id = None
    if persist:
        db = ChatDatabase()
        session_id, _ = db.get_or_create_active_session()
        raw_history = db.get_session_messages(session_id)
        history = [{"role": m["role"], "content": m["content"]} for m in raw_history]

    try:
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

        while True:
            try:
                user_input = input("You: ").strip()

                if not user_input:
                    continue

                cmd = user_input.lower()

                if cmd in ("/quit", "quit", ":q"):
                    break

                if cmd in ("/exit", "exit"):
                    raw_watch = input(
                        "Enter error suggestion .txt file path (or press Enter to exit without watching): "
                    ).strip()
                    if not raw_watch:
                        break
                    watch_path, _ = _parse_file_args(raw_watch)
                    if watch_path is None:
                        break
                    action = watch_terminal(watch_path, provider_manager)
                    if action == "quit":
                        break
                    continue

                if cmd == "/watch" or cmd.startswith("/watch "):
                    raw_watch = user_input[6:].strip()
                    if not raw_watch:
                        raw_watch = input(
                            "Enter error suggestion .txt file path (or press Enter to cancel): "
                        ).strip()
                    watch_path, _ = _parse_file_args(raw_watch)
                    if watch_path is None:
                        continue
                    action = watch_terminal(watch_path, provider_manager)
                    if action == "quit":
                        break
                    continue

                if cmd == "/help":
                    print_help(persist=persist)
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

                response, winning_provider = provider_manager.generate(user_input, history[-20:])

                if response:
                    if db is not None and session_id is not None:
                        db.add_message(session_id, "user", user_input)
                        db.add_message(session_id, "bot", response)
                    history.append({"role": "user", "content": user_input})
                    history.append({"role": "bot", "content": response})

                    formatted = format_response(response)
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
