#!/usr/bin/env python3
"""
Simple Terminal AI Chatbot
A minimalist terminal chatbot with multi-provider automatic fallback
(Groq -> OpenRouter -> Ollama) and conversation memory.
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

from config import BASE_DIR, APP_NAME, APP_VERSION, GLOBAL_ENV_FILE, save_api_key_to_env
from database import ChatDatabase
from providers import MultiProviderManager, reload_env_vars


def print_help():
    """Prints list of supported commands."""
    print("""
Commands:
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


def apply_and_save_key(key: str, provider_manager: MultiProviderManager) -> str:
    """Applies and saves an API key globally to ~/.terminal_ai_chatbot/.env."""
    clean = key.strip()
    if not clean or len(clean) < 15:
        return "Invalid key provided (too short). Key was not saved."

    if clean.startswith("sk-or-"):
        save_api_key_to_env("OPENROUTER_API_KEY", clean)
        reload_env_vars()
        provider_manager.providers["openrouter"].refresh_config()
        provider_manager.current_provider_name = "openrouter"
        return "[✔] OpenRouter API key saved to ~/.terminal_ai_chatbot/.env and activated!"
    else:
        save_api_key_to_env("GROQ_API_KEY", clean)
        reload_env_vars()
        provider_manager.providers["groq"].refresh_config()
        provider_manager.current_provider_name = "groq"
        return "[✔] Groq API key saved to ~/.terminal_ai_chatbot/.env and activated!"


def ensure_api_keys(provider_manager: MultiProviderManager):
    """Prompts for an API key on first run if no provider is configured or reachable."""
    groq_p = provider_manager.providers.get("groq")
    or_p = provider_manager.providers.get("openrouter")
    ollama_p = provider_manager.providers.get("ollama")

    if not groq_p.is_configured() and not or_p.is_configured() and not ollama_p.is_reachable():
        print("==================================================")
        print(" Welcome to Terminal AI Chatbot")
        print("==================================================")
        print("No active AI provider detected.")
        print("Please configure an API key to start chatting:")
        print("  1. Free Groq key (Recommended, takes 10s):")
        print("     https://console.groq.com/keys")
        print("  2. OpenRouter key:")
        print("     https://openrouter.ai/keys")
        print("  3. Or run Ollama locally:")
        print("     https://ollama.com\n")
        try:
            user_key = input("Enter API Key (Groq 'gsk_...' or OpenRouter 'sk-or-...'): ").strip()
            if user_key:
                msg = apply_and_save_key(user_key, provider_manager)
                print(f"\n{msg}\n")
        except (KeyboardInterrupt, EOFError):
            sys.exit(0)


def main():
    reload_env_vars()
    provider_manager = MultiProviderManager()
    ensure_api_keys(provider_manager)

    db = ChatDatabase()
    session_id, _ = db.get_or_create_active_session()
    raw_history = db.get_session_messages(session_id)
    history = [{"role": m["role"], "content": m["content"]} for m in raw_history]

    while True:
        try:
            user_input = input("You: ").strip()

            if not user_input:
                continue

            cmd = user_input.lower()

            # Exit command
            if cmd in ("/exit", "exit", "quit", ":q"):
                break

            # Help command
            if cmd == "/help":
                print_help()
                continue

            # Display active provider
            if cmd == "/provider":
                active = provider_manager.get_current_provider()
                model_info = getattr(active, "model", "")
                print(f"\nCurrent Provider: {active.display_name}" + (f" (Model: {model_info})\n" if model_info else "\n"))
                continue

            # Show all providers and status
            if cmd == "/showproviders":
                print(f"\n{provider_manager.show_providers()}\n")
                continue

            # Switch to Groq
            if cmd == "/groq":
                _, msg = provider_manager.set_provider("groq")
                print(f"\n{msg}\n")
                continue

            # Switch to OpenRouter
            if cmd == "/openrouter":
                _, msg = provider_manager.set_provider("openrouter")
                print(f"\n{msg}\n")
                continue

            # Switch to Ollama
            if cmd == "/ollama":
                _, msg = provider_manager.set_provider("ollama")
                print(f"\n{msg}\n")
                continue

            # Key management commands (/key and /setkey)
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
                    msg = apply_and_save_key(new_key, provider_manager)
                    print(f"\n{msg}\n")
                continue

            if cmd.startswith("/key "):
                new_key = user_input.split(maxsplit=1)[1].strip()
                msg = apply_and_save_key(new_key, provider_manager)
                print(f"\n{msg}\n")
                continue

            if cmd.startswith("/setkey"):
                parts = user_input.split()
                if len(parts) == 3:
                    target = parts[1].lower()
                    val = parts[2].strip()
                    if target in ("groq", "openrouter"):
                        var_name = "GROQ_API_KEY" if target == "groq" else "OPENROUTER_API_KEY"
                        save_api_key_to_env(var_name, val)
                        reload_env_vars()
                        provider_manager.providers[target].refresh_config()
                        provider_manager.current_provider_name = target
                        print(f"\n[✔] {target.title()} API key saved and activated!\n")
                        continue
                print("\nUsage: /setkey groq <key>  or  /setkey openrouter <key>\n")
                continue

            # Clear session history
            if cmd in ("/clear", "clear"):
                db.clear_session_messages(session_id)
                history.clear()
                print("\n[Chat history cleared]\n")
                continue

            # Process AI query with multi-provider fallback
            response, winning_provider = provider_manager.generate(user_input, history)

            if response:
                # Save to database memory and local history
                db.add_message(session_id, "user", user_input)
                db.add_message(session_id, "bot", response)
                history.append({"role": "user", "content": user_input})
                history.append({"role": "bot", "content": response})

                print(f"\nBot:\n\n{response}\n\nCurrent Provider: {winning_provider}\n")
            else:
                print(f"\n{provider_manager.get_failure_summary()}\n")

        except (KeyboardInterrupt, EOFError):
            print()
            break
        except Exception as err:
            print(f"\nError: {err}\n")


if __name__ == "__main__":
    main()
