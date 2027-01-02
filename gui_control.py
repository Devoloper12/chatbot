"""
=============================================================================
GUI Control (Mouse & Keyboard Automation for VS Code)
=============================================================================
Lets the AI physically control VS Code with the mouse and keyboard using
optional `pyautogui`:
- Always prints a full step-by-step action plan and asks [y/N] approval first
- Keeps PyAutoGUI FAILSAFE enabled (move mouse to top-left corner to abort)
- Gracefully handles missing `pyautogui` or headless Linux environments
=============================================================================
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


GUI_PLAN_PROMPT = (
    "You are a desktop automation planner controlling VS Code with mouse and keyboard. "
    "Convert the user's request into a single JSON object (no markdown fences, no extra prose):\n"
    "{\n"
    '  "summary": "Short 1-sentence description",\n'
    '  "actions": [\n'
    '    {"type": "open_vscode", "path": ""},\n'
    '    {"type": "wait", "seconds": 1.0},\n'
    '    {"type": "hotkey", "keys": ["ctrl", "p"]},\n'
    '    {"type": "type", "text": "hello", "interval": 0.02},\n'
    '    {"type": "press", "key": "enter"},\n'
    '    {"type": "move", "x": 500, "y": 400},\n'
    '    {"type": "click", "x": 500, "y": 400, "button": "left"},\n'
    '    {"type": "double_click", "x": 500, "y": 400},\n'
    '    {"type": "scroll", "clicks": -3}\n'
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- Prefer reliable VS Code keyboard shortcuts (ctrl+p quick open, ctrl+n new file, "
    "ctrl+s save, ctrl+shift+p command palette, ctrl+` terminal) over guessed pixel coordinates.\n"
    "- On macOS use 'command' instead of 'ctrl'.\n"
    "- Keep wait seconds <= 5.0 and total actions <= 30.\n"
    "- Never output destructive shell commands like rm -rf or format."
)

MAX_ACTIONS = 30
MAX_WAIT_SECONDS = 5.0


def has_pyautogui() -> bool:
    """Returns True if pyautogui is importable."""
    try:
        import pyautogui  # noqa: F401
        return True
    except Exception:
        return False


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def describe_action(action: Dict[str, Any]) -> str:
    """Returns a human-readable single-line description of a GUI action."""
    kind = str(action.get("type") or "").lower()
    if kind == "open_vscode":
        p = str(action.get("path") or "").strip()
        return f"Open VS Code ({p or 'current folder'})"
    if kind == "wait":
        secs = min(MAX_WAIT_SECONDS, max(0.0, float(action.get("seconds") or 0.5)))
        return f"Wait {secs:.1f}s"
    if kind == "hotkey":
        keys = [str(k) for k in (action.get("keys") or []) if str(k).strip()]
        return f"Press hotkey: {'+'.join(keys)}"
    if kind == "press":
        return f"Press key: {action.get('key', '')}"
    if kind == "type":
        txt = str(action.get("text") or "")
        preview = txt.replace("\n", "\\n")
        if len(preview) > 50:
            preview = preview[:47] + "..."
        return f"Type: \"{preview}\""
    if kind == "move":
        return f"Move mouse to ({action.get('x')}, {action.get('y')})"
    if kind == "click":
        btn = action.get("button", "left")
        x, y = action.get("x"), action.get("y")
        if x is not None and y is not None:
            return f"Click ({btn}) at ({x}, {y})"
        return f"Click ({btn})"
    if kind == "double_click":
        x, y = action.get("x"), action.get("y")
        if x is not None and y is not None:
            return f"Double-click at ({x}, {y})"
        return "Double-click"
    if kind == "scroll":
        return f"Scroll {action.get('clicks', 0)} step(s)"
    return f"Unknown action: {kind}"


def format_action_plan(actions: List[Dict[str, Any]]) -> str:
    """Formats planned GUI actions as a numbered preview."""
    lines = ["Planned GUI actions:"]
    for idx, act in enumerate(actions[:MAX_ACTIONS], 1):
        lines.append(f"  {idx}. {describe_action(act)}")
    lines.append("Safety: move mouse to the top-left corner anytime to abort.")
    return "\n".join(lines)


def execute_gui_actions(
    actions: List[Dict[str, Any]],
    default_dir: Optional[Path] = None,
    announce_fn: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str]:
    """Executes a validated list of mouse/keyboard actions using pyautogui."""
    try:
        import pyautogui
    except Exception as err:
        return (
            False,
            "Mouse/keyboard control requires 'pyautogui'. Install it with:\n"
            "  python -m pip install pyautogui\n"
            f"(Details: {err})",
        )

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.1

    def _say(msg: str) -> None:
        if announce_fn is not None:
            announce_fn(msg)

    executed = 0
    for act in actions[:MAX_ACTIONS]:
        kind = str(act.get("type") or "").lower()
        try:
            if kind == "open_vscode":
                raw_path = str(act.get("path") or "").strip()
                target = Path(raw_path).expanduser() if raw_path else (default_dir or Path.cwd())
                code_bin = shutil.which("code") or shutil.which("code.cmd")
                if not code_bin:
                    return False, "VS Code CLI ('code') was not found on PATH."
                _say(f"Opening VS Code ({target})...")
                subprocess.Popen(
                    [code_bin, str(target)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            elif kind == "wait":
                secs = min(MAX_WAIT_SECONDS, max(0.0, float(act.get("seconds") or 0.5)))
                _say(f"Waiting {secs:.1f}s...")
                time.sleep(secs)
            elif kind == "hotkey":
                keys = [str(k).strip().lower() for k in (act.get("keys") or []) if str(k).strip()]
                if keys:
                    _say(f"Pressing {'+'.join(keys)}...")
                    pyautogui.hotkey(*keys)
            elif kind == "press":
                key = str(act.get("key") or "").strip().lower()
                if key:
                    _say(f"Pressing {key}...")
                    pyautogui.press(key)
            elif kind == "type":
                text = str(act.get("text") or "")
                interval = min(0.1, max(0.0, float(act.get("interval") or 0.02)))
                if text:
                    _say("Typing...")
                    pyautogui.write(text, interval=interval)
            elif kind == "move":
                x, y = int(act.get("x")), int(act.get("y"))
                _say(f"Moving mouse to ({x}, {y})...")
                pyautogui.moveTo(x, y, duration=0.25)
            elif kind == "click":
                btn = str(act.get("button") or "left").lower()
                x, y = act.get("x"), act.get("y")
                if x is not None and y is not None:
                    _say(f"Clicking ({int(x)}, {int(y)})...")
                    pyautogui.click(int(x), int(y), button=btn)
                else:
                    _say("Clicking...")
                    pyautogui.click(button=btn)
            elif kind == "double_click":
                x, y = act.get("x"), act.get("y")
                if x is not None and y is not None:
                    _say(f"Double-clicking ({int(x)}, {int(y)})...")
                    pyautogui.doubleClick(int(x), int(y))
                else:
                    _say("Double-clicking...")
                    pyautogui.doubleClick()
            elif kind == "scroll":
                clicks = int(act.get("clicks") or 0)
                _say(f"Scrolling {clicks}...")
                pyautogui.scroll(clicks)
            else:
                continue
            executed += 1
        except pyautogui.FailSafeException:
            return False, "Aborted by FailSafe (mouse moved to top-left corner)."
        except Exception as err:
            return False, f"GUI action '{kind}' failed: {err}"

    return True, f"Completed {executed} GUI action(s)."


def handle_gui_request(
    user_text: str,
    provider_manager,
    project_dir: Optional[Path] = None,
    confirm_fn: Optional[Callable[[str], bool]] = None,
) -> Tuple[bool, str]:
    """
    Plans mouse/keyboard actions via the AI provider, displays a preview,
    asks explicit [y/N] approval, and executes them safely.
    """
    def _say(msg: str) -> None:
        print(f"\nAI: {msg}", flush=True)

    def _confirm(msg: str) -> bool:
        if confirm_fn is not None:
            return confirm_fn(msg)
        try:
            ans = input(f"\n{msg} [y/N]: ").strip().lower()
            return ans in ("y", "yes")
        except (KeyboardInterrupt, EOFError):
            print()
            return False

    if os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return False, "No desktop display detected (headless terminal). GUI control needs a graphical session."

    os_label = "macOS" if os.uname().sysname == "Darwin" else ("Windows" if os.name == "nt" else "Linux") if hasattr(os, "uname") else ("Windows" if os.name == "nt" else "Linux")
    prompt = (
        f"OS: {os_label}\n"
        f"Project directory: {project_dir or Path.cwd()}\n"
        f"User request: {user_text}"
    )

    raw, _ = provider_manager.generate(
        prompt, [], silent=True, system_prompt=GUI_PLAN_PROMPT
    )
    if not raw:
        return False, provider_manager.get_failure_summary()

    plan = _extract_json_obj(raw)
    if not plan:
        return False, "Could not build a valid GUI action plan from the AI response."

    actions = plan.get("actions") or []
    if not isinstance(actions, list) or not actions:
        return True, str(plan.get("summary") or "No GUI actions needed.")

    summary = str(plan.get("summary") or "").strip()
    if summary:
        _say(summary)

    print("\n" + format_action_plan(actions))
    if not _confirm("Execute these mouse/keyboard actions?"):
        return True, "GUI actions cancelled."

    if not has_pyautogui():
        return (
            False,
            "Mouse/keyboard control requires 'pyautogui'. Install it with:\n"
            "  python -m pip install pyautogui",
        )

    return execute_gui_actions(actions, default_dir=project_dir, announce_fn=_say)
