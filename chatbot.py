#!/usr/bin/env python3
"""
Simple Terminal AI Chatbot
A minimalist terminal chatbot with multi-provider automatic fallback
(Groq -> OpenRouter -> Ollama) and automatic session cleanup on exit.
"""

import atexit
import os
import signal
import sys
from typing import Dict, List, Optional, Set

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
  /provider       - Display current active provider
  /showproviders  - Show all providers, status, and priority
  /groq           - Switch to Groq (Primary)
  /openrouter     - Switch to OpenRouter (Secondary)
  /ollama         - Switch to Ollama (Fallback)
  /clear          - Clear current conversation history
  /help           - Show this help message
  /exit           - Exit the chatbot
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
        print(f"Usage: chatbot [--save] [--version] [--help]\n")
        print("By default, conversations and session details are kept in memory only")
        print("and cleared automatically when the terminal closes.")
        print("Pass --save to persist chat history and API keys to ~/.terminal_ai_chatbot.")
        return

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
        while True:
            try:
                user_input = input("You: ").strip()

                if not user_input:
                    continue

                cmd = user_input.lower()

                if cmd in ("/exit", "exit", "quit", ":q"):
                    break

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
