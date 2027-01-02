"""
=============================================================================
Ollama-Style Interactive Terminal Launcher Menu
=============================================================================
Provides a clean monochrome arrow-key launcher matching Ollama's startup UI
using `prompt_toolkit` (already a dependency; falls back cleanly on non-TTY).
=============================================================================
"""

from typing import List, Optional, Tuple


MenuItem = Tuple[str, str, str]  # (action_id, title, subtitle)

MAIN_MENU_ITEMS: List[MenuItem] = [
    ("chat", "Chat with a model", "Start an interactive chat with automatic fallback"),
    ("file", "Solve a text file", "Read question(s) from a .txt file and write the solution"),
    ("watch", "Watch terminal errors", "Show AI fixes in the terminal or log silently to a .txt file"),
    ("health", "PC Health check", "Inspect CPU, RAM, disk, uptime, and battery status"),
    ("files", "File system control", "Create, move, copy, search, read files, and organize Downloads"),
    ("configure", "Configure provider & key", "Switch Groq / OpenRouter / Ollama, model, or API key"),
]


def _run_fallback_menu(header: str, items: List[MenuItem]) -> Optional[str]:
    """Plain numbered menu fallback when prompt_toolkit is unavailable on a terminal."""
    print(f"\n{header}\n")
    for idx, (_, title, subtitle) in enumerate(items, 1):
        print(f"  {idx}. {title}")
        print(f"     {subtitle}")
    print()
    while True:
        try:
            raw = input(f"Select option (1-{len(items)}, or 'q' to quit): ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            return None
        if raw in ("q", "quit", "exit"):
            return None
        if raw.isdigit():
            choice_idx = int(raw) - 1
            if 0 <= choice_idx < len(items):
                return items[choice_idx][0]
        print(f"Please enter a number from 1 to {len(items)}, or 'q' to quit.")


def _run_menu(
    header: str,
    items: List[MenuItem],
    footer: str = "↑/↓ navigate • enter launch • → configure • esc quit",
    allow_configure_key: bool = True,
) -> Optional[str]:
    """
    Displays a monochrome arrow-key menu using prompt_toolkit and returns the
    selected action_id, 'configure' on Right Arrow (if enabled), or None on Esc/Ctrl+C.
    Falls back to a clean numbered menu if prompt_toolkit is unavailable or fails.
    """
    try:
        from prompt_toolkit.application import Application
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import Layout
        from prompt_toolkit.layout.containers import Window
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.styles import Style
    except ImportError:
        return _run_fallback_menu(header, items)

    state = {"index": 0, "result": None}

    def _render_text() -> FormattedText:
        frags: List[Tuple[str, str]] = [("class:header", f"{header}\n\n")]
        for i, (_, title, subtitle) in enumerate(items):
            if i == state["index"]:
                frags.append(("class:selected", f"▸ {title}"))
            else:
                frags.append(("class:item", f"  {title}"))
            frags.append(("", "\n"))
            frags.append(("class:desc", f"    {subtitle}\n\n"))
        frags.append(("class:footer", f"{footer}\n"))
        return FormattedText(frags)

    kb = KeyBindings()

    @kb.add("up")
    def _up(event):
        state["index"] = (state["index"] - 1) % len(items)

    @kb.add("down")
    def _down(event):
        state["index"] = (state["index"] + 1) % len(items)

    @kb.add("k")
    def _k(event):
        state["index"] = (state["index"] - 1) % len(items)

    @kb.add("j")
    def _j(event):
        state["index"] = (state["index"] + 1) % len(items)

    @kb.add("enter")
    def _enter(event):
        state["result"] = items[state["index"]][0]
        event.app.exit()

    @kb.add("right")
    def _right(event):
        if allow_configure_key:
            state["result"] = "configure"
            event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    @kb.add("c-d")
    def _cancel(event):
        state["result"] = None
        event.app.exit()

    style = Style.from_dict({
        "header": "bold #e4e4e4",
        "selected": "bg:#3a3a3a #ffffff bold",
        "item": "#d0d0d0",
        "desc": "#888888",
        "footer": "#888888",
    })

    try:
        app = Application(
            layout=Layout(Window(content=FormattedTextControl(_render_text))),
            key_bindings=kb,
            style=style,
            full_screen=False,
            erase_when_done=True,
        )
        app.run()
        return state["result"]
    except Exception:
        return _run_fallback_menu(header, items)


def show_main_menu(app_name: str, app_version: str, provider_label: str) -> Optional[str]:
    """Shows the Ollama-style main startup launcher menu."""
    items = list(MAIN_MENU_ITEMS)
    # Show current provider right in the chat subtitle
    items[0] = ("chat", "Chat with a model", f"Start an interactive chat ({provider_label})")
    header = f"{app_name} {app_version}"
    return _run_menu(header, items, allow_configure_key=True)


def show_provider_select_menu(app_name: str, app_version: str) -> Optional[str]:
    """Asks the user which AI provider they prefer on startup."""
    items: List[MenuItem] = [
        ("groq", "Groq", "Fast cloud AI (enter your Groq API key)"),
        ("openrouter", "OpenRouter", "Multi-model router (enter your OpenRouter API key)"),
        ("ollama", "Ollama (still in development)", "Local offline models - still in development"),
    ]
    header = f"{app_name} {app_version} — Which provider do you prefer?"
    return _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc quit",
        allow_configure_key=False,
    )


def show_watch_mode_menu(app_name: str, app_version: str) -> Optional[str]:
    """Asks where watch mode should display AI error fix suggestions."""
    items: List[MenuItem] = [
        ("terminal", "Show error fix in terminal", "Print AI fix suggestions right below errors in the terminal"),
        ("file", "Show error fix in .txt document", "Keep the terminal clean and write AI fixes only to a .txt file"),
    ]
    header = f"{app_name} {app_version} — Watch Mode"
    return _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc back",
        allow_configure_key=False,
    )


def show_watch_suggestions_menu(
    app_name: str,
    app_version: str,
    mode_label: str,
) -> Optional[bool]:
    """Asks whether live command suggestions should be ON or OFF in watch mode."""
    items: List[MenuItem] = [
        ("on", "Live command suggestions: ON", "Show matching commands, subcommands, and paths as you type"),
        ("off", "Live command suggestions: OFF", "Plain terminal prompt without the live suggestion dropdown"),
    ]
    header = f"{app_name} {app_version} — Watch Mode ({mode_label})"
    choice = _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc back",
        allow_configure_key=False,
    )
    if choice == "on":
        return True
    if choice == "off":
        return False
    return None


def show_pc_health_menu(app_name: str, app_version: str) -> Optional[str]:
    """Shows the PC Health submenu (summary or Resource Usage Analyzer)."""
    items: List[MenuItem] = [
        ("summary", "PC Health summary", "Inspect OS, CPU, RAM, disk, uptime, and battery status"),
        ("analyzer", "Resource Usage Analyzer", "Inspect top RAM & CPU processes and usage insights"),
        ("back", "Back", "Return to main menu"),
    ]
    header = f"{app_name} {app_version} — PC Health"
    return _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc back",
        allow_configure_key=False,
    )


def show_file_manager_menu(app_name: str, app_version: str) -> Optional[str]:
    """Shows the File System Control submenu."""
    items: List[MenuItem] = [
        ("create_file", "Create a file", "Create a new file with optional initial content"),
        ("create_folder", "Create a folder", "Create a new folder (and parent folders if needed)"),
        ("rename", "Rename file or folder", "Rename an existing file or directory"),
        ("delete", "Delete file or folder", "Delete a file or folder (asks confirmation first)"),
        ("move", "Move file or folder", "Move a file or folder to another location"),
        ("copy", "Copy file or folder", "Copy a file or folder to another location"),
        ("search", "Search for files", "Find files by name or pattern (e.g. *.py)"),
        ("read", "Read TXT / PDF / code file", "Display text from TXT, code, or PDF files"),
        ("organize", "Organize Downloads", "Sort top-level Downloads files into category folders"),
        ("back", "Back", "Return to main menu"),
    ]
    header = f"{app_name} {app_version} — File System Control"
    return _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc back",
        allow_configure_key=False,
    )


def show_configure_menu(
    app_name: str,
    app_version: str,
    current_provider: str,
    current_model: str,
) -> Optional[str]:
    """Shows the provider / model / API key configuration submenu."""
    items: List[MenuItem] = [
        ("groq", "Use Groq (Primary)", "Fast cloud inference with automatic fallback"),
        ("openrouter", "Use OpenRouter (Secondary)", "Free & multi-model router fallback"),
        ("ollama", "Use Ollama (still in development)", "Local offline models - still in development"),
        ("model", "Change model", f"Current model: {current_model}"),
        ("key", "Set / update API key", "Activated for this session (clears on exit)"),
        ("back", "Back", "Return to main menu"),
    ]
    header = f"{app_name} {app_version} — Configure ({current_provider})"
    return _run_menu(
        header,
        items,
        footer="↑/↓ navigate • enter select • esc back",
        allow_configure_key=False,
    )
