"""
=============================================================================
AI Project Coding Assistant
=============================================================================
Natural-language project assistant for Terminal AI Chatbot:
- Open project in VS Code
- Project understanding (tree inspection + relevant file context)
- Code generation & multi-file editing
- File creation & approval-gated deletion
- Unified diff preview before applying any change
- Code explanation
- Automatic test/syntax check runner
=============================================================================
"""

import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from gui_control import handle_gui_request, has_pyautogui


SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".next",
    ".cache",
}

TEXT_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".scss",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md", ".txt",
    ".c", ".cpp", ".h", ".hpp", ".java", ".go", ".rs", ".rb", ".php",
    ".sql", ".sh", ".bat", ".ps1", ".env.example",
}

PRIORITY_FILES = (
    "app.py", "main.py", "manage.py", "server.py", "index.py",
    "index.js", "index.ts", "server.js", "package.json", "requirements.txt",
    "pyproject.toml", "README.md",
)

PROJECT_AGENT_PROMPT = (
    "You are a careful AI software engineering assistant inside a terminal chatbot. "
    "You will receive a project file tree, relevant existing file contents, and a user request.\n"
    "Respond with ONLY a single valid JSON object (no markdown fences, no extra prose):\n"
    "{\n"
    '  "summary": "Short 1-sentence plan",\n'
    '  "explanation": "Concise explanation of the changes or answer to the question",\n'
    '  "completion_message": "Short done message, e.g. Login page created successfully.",\n'
    '  "run_tests": false,\n'
    '  "operations": [\n'
    '    {"action": "create", "path": "relative/path.ext", "content": "full file content"},\n'
    '    {"action": "edit", "path": "relative/path.ext", "content": "full updated file content"},\n'
    '    {"action": "delete", "path": "relative/path.ext"}\n'
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- Paths in operations MUST be relative to the project root (no '..' traversal).\n"
    "- For 'edit', provide the complete updated file content preserving existing code.\n"
    "- Only include files in 'operations' that must be created, edited, or deleted.\n"
    "- Keep generated code clean and concise so responses stay fast.\n"
    "- Only include 'delete' if the user explicitly asked to remove a file.\n"
    "- If the user only asks to explain code or answer a question, return \"operations\": [].\n"
    "- Follow the project's existing conventions and folder structure."
)


def _is_safe_relative(project_dir: Path, rel_path: str) -> Optional[Path]:
    """Ensures an AI-proposed path stays strictly inside project_dir."""
    cleaned = rel_path.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        return None
    root = project_dir.resolve()
    candidate = (root / cleaned).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def inspect_project(project_dir: Path, max_entries: int = 50) -> List[str]:
    """Returns a clean list of top-level and shallow entries in project_dir."""
    entries: List[str] = []
    if not project_dir.exists() or not project_dir.is_dir():
        return entries
    try:
        children = sorted(
            project_dir.iterdir(),
            key=lambda p: (not p.is_dir(), p.name.lower()),
        )
    except OSError:
        return entries

    for child in children:
        if child.name in SKIP_DIRS or child.name.startswith("."):
            continue
        if child.is_dir():
            entries.append(f"{child.name}/")
            if len(entries) >= max_entries:
                break
        else:
            entries.append(child.name)
            if len(entries) >= max_entries:
                break
    return entries


def _collect_all_code_files(project_dir: Path, max_files: int = 80) -> List[Path]:
    files: List[Path] = []
    try:
        for dirpath, dirnames, filenames in os.walk(project_dir):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            )
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if fpath.suffix.lower() in TEXT_EXTENSIONS or fname in PRIORITY_FILES:
                    files.append(fpath)
                    if len(files) >= max_files:
                        return files
    except OSError:
        pass
    return files


def collect_project_context(
    project_dir: Path,
    query: str,
    max_files: int = 6,
    max_total_chars: int = 10000,
) -> Tuple[List[str], str]:
    """Reads the most relevant project files so the AI understands existing code."""
    tree = inspect_project(project_dir)
    all_files = _collect_all_code_files(project_dir)
    q_lower = query.lower()

    def _score(path: Path) -> Tuple[int, int, str]:
        name_lower = path.name.lower()
        rel_lower = path.relative_to(project_dir).as_posix().lower()
        mentioned = 0 if (name_lower in q_lower or rel_lower in q_lower) else 1
        priority = 0 if path.name in PRIORITY_FILES else 1
        return (mentioned, priority, rel_lower)

    ranked = sorted(all_files, key=_score)
    chunks: List[str] = []
    total_chars = 0

    for fpath in ranked[:max_files]:
        if total_chars >= max_total_chars:
            break
        try:
            content = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(content) > 2800:
            content = content[:2800] + "\n... [truncated] ..."
        rel = fpath.relative_to(project_dir).as_posix()
        chunks.append(f"### File: {rel}\n{content}")
        total_chars += len(content)

    return tree, "\n\n".join(chunks)


def open_in_vscode(project_dir: Path) -> Tuple[bool, str]:
    """Opens project_dir in VS Code if the `code` CLI is available."""
    code_bin = shutil.which("code") or shutil.which("code.cmd")
    if not code_bin:
        return False, "VS Code CLI ('code') was not found on PATH."
    try:
        subprocess.Popen(
            [code_bin, str(project_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, f"Opened {project_dir.name} in VS Code."
    except OSError as err:
        return False, f"Failed to open VS Code: {err}"


def detect_and_run_tests(project_dir: Path) -> Tuple[bool, str, str]:
    """Runs detected project tests or falls back to Python syntax checking."""
    has_py_files = any(p.suffix == ".py" for p in _collect_all_code_files(project_dir, max_files=40))
    has_tests = (project_dir / "tests").is_dir() or any(
        p.name.startswith("test_") and p.suffix == ".py"
        for p in _collect_all_code_files(project_dir, max_files=40)
    )

    cmd: Optional[List[str]] = None
    if has_tests and shutil.which("pytest"):
        cmd = ["pytest", "-q"]
    elif has_tests:
        cmd = [sys.executable, "-m", "unittest", "discover"]
    elif (project_dir / "package.json").is_file() and shutil.which("npm"):
        try:
            pkg = json.loads((project_dir / "package.json").read_text(encoding="utf-8"))
            test_script = str((pkg.get("scripts") or {}).get("test") or "")
            if test_script and "no test specified" not in test_script.lower():
                cmd = ["npm", "test"]
        except Exception:
            pass
    elif has_py_files:
        py_files = [
            str(p.relative_to(project_dir))
            for p in _collect_all_code_files(project_dir, max_files=30)
            if p.suffix == ".py"
        ]
        if py_files:
            cmd = [sys.executable, "-m", "py_compile"] + py_files

    if not cmd:
        return True, "none", "No test suite or Python files detected."

    cmd_str = " ".join(cmd)
    try:
        res = subprocess.run(
            cmd,
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            timeout=60,
        )
        output = ((res.stdout or "") + (res.stderr or "")).strip()
        if not output:
            output = "All checks passed." if res.returncode == 0 else f"Exited with code {res.returncode}."
        return res.returncode == 0, cmd_str, output
    except Exception as err:
        return False, cmd_str, str(err)


def build_diff_preview(
    project_dir: Path,
    operations: List[Dict[str, Any]],
    max_lines_per_file: int = 40,
) -> str:
    """Builds a unified diff preview for proposed create/edit/delete operations."""
    sections: List[str] = []
    for op in operations:
        action = str(op.get("action") or "").lower()
        rel_path = str(op.get("path") or "").strip()
        target = _is_safe_relative(project_dir, rel_path)
        if target is None:
            sections.append(f"[SKIPPED unsafe path] {rel_path}")
            continue

        if action == "delete":
            sections.append(f"DELETE: {rel_path}")
            continue

        new_content = str(op.get("content") or "")
        if action == "create" or not target.exists():
            old_lines: List[str] = []
            header_from = "/dev/null"
        else:
            try:
                old_lines = target.read_text(encoding="utf-8", errors="replace").splitlines(True)
            except OSError:
                old_lines = []
            header_from = f"a/{rel_path}"

        new_lines = new_content.splitlines(True)
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=header_from,
                tofile=f"b/{rel_path}",
                n=2,
            )
        )
        if not diff_lines:
            sections.append(f"NO CHANGE: {rel_path}")
            continue
        if len(diff_lines) > max_lines_per_file:
            diff_lines = diff_lines[:max_lines_per_file] + [
                f"... ({len(diff_lines) - max_lines_per_file} more diff lines) ...\n"
            ]
        sections.append("".join(diff_lines).rstrip())
    return "\n\n".join(sections)


def _copy_to_clipboard(text: str) -> bool:
    """Copies exact UTF-8 text to the OS clipboard using built-in tools (no extra deps)."""
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "$input | Set-Clipboard",
                ],
                input=text,
                text=True,
                encoding="utf-8",
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return True
        except Exception:
            return False

    if sys.platform == "darwin":
        try:
            subprocess.run(
                ["pbcopy"],
                input=text.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return True
        except Exception:
            return False

    for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"], ["wl-copy"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(
                    cmd,
                    input=text.encode("utf-8"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
                return True
            except Exception:
                continue
    return False


def _visually_code_in_vscode(
    file_entries: List[Tuple[str, Path, str]],
    announce_fn: Callable[[str], None],
) -> None:
    """
    Visibly updates files inside VS Code without ever corrupting indentation,
    truncating lines, or writing into the wrong tab:
    1. Smoothly moves the mouse into VS Code and clicks to focus.
    2. Opens each exact file path with `code -r <path>` (guaranteed right tab).
    3. Replaces editor content cleanly using clipboard paste (Ctrl+V / Cmd+V)
       and saves (Ctrl+S), preserving exact formatting and Unicode characters.
    """
    if not file_entries:
        return
    if os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return
    if not has_pyautogui():
        return

    try:
        import pyautogui
    except Exception:
        return

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
    mod_key = "command" if sys.platform == "darwin" else "ctrl"
    code_bin = shutil.which("code") or shutil.which("code.cmd")

    try:
        width, height = pyautogui.size()
        announce_fn("Focusing VS Code...")
        pyautogui.moveTo(width // 2, height // 2, duration=0.35)
        pyautogui.click()
        time.sleep(0.2)

        for rel_path, target_path, final_content in file_entries[:5]:
            announce_fn(f"Opening {rel_path} in VS Code...")
            if code_bin:
                # Open the exact file in the existing VS Code window (no Quick Open race)
                subprocess.Popen(
                    [code_bin, "-r", str(target_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.65)
            else:
                pyautogui.hotkey(mod_key, "p")
                time.sleep(0.35)
                pyautogui.write(rel_path, interval=0.025)
                pyautogui.press("enter")
                time.sleep(0.6)

            if _copy_to_clipboard(final_content):
                announce_fn(f"Updating {rel_path} in VS Code...")
                pyautogui.hotkey(mod_key, "a")
                time.sleep(0.08)
                pyautogui.press("backspace")
                time.sleep(0.08)
                pyautogui.hotkey(mod_key, "v")
                time.sleep(0.15)
                pyautogui.hotkey(mod_key, "s")
                time.sleep(0.2)
            # Always keep the exact clean content on disk as well
            try:
                target_path.write_text(final_content, encoding="utf-8")
            except OSError:
                pass
            pyautogui.scroll(-2)
            time.sleep(0.15)
    except pyautogui.FailSafeException:
        announce_fn("Live coding stopped (mouse moved to top-left corner).")
    except Exception:
        pass


def apply_operations(
    project_dir: Path,
    operations: List[Dict[str, Any]],
    announce_fn: Callable[[str], None],
) -> Tuple[int, List[str], List[Tuple[str, Path, str]]]:
    """Applies approved create/edit/delete operations with live status lines."""
    applied = 0
    errors: List[str] = []
    touched_files: List[Tuple[str, Path, str]] = []

    for op in operations:
        action = str(op.get("action") or "").lower()
        rel_path = str(op.get("path") or "").strip()
        target = _is_safe_relative(project_dir, rel_path)
        if target is None:
            errors.append(f"Blocked unsafe path: {rel_path}")
            continue

        try:
            if action == "create":
                content = str(op.get("content") or "")
                announce_fn(f"Creating {rel_path}...")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                applied += 1
                touched_files.append((rel_path, target, content))
            elif action == "edit":
                content = str(op.get("content") or "")
                announce_fn(f"Updating {rel_path}...")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                applied += 1
                touched_files.append((rel_path, target, content))
            elif action == "delete":
                if not target.exists():
                    continue
                announce_fn(f"Deleting {rel_path}...")
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                applied += 1
        except OSError as err:
            errors.append(f"{rel_path}: {err}")

    return applied, errors, touched_files


def _repair_json_text(text: str) -> str:
    """Repairs common LLM JSON mistakes (trailing commas, missing '}' before ']')."""
    # Remove trailing commas before closing '}' or ']'
    repaired = re.sub(r",\s*([}\]])", r"\1", text)
    # Fix missing '}' for an object inside an array right before ']' (common LLM slip)
    repaired = re.sub(r'("\s*)\n(\s*\])', r'\1\n}\n\2', repaired)
    # Balance unclosed '{' or '[' in reverse order if needed
    stack: List[str] = []
    in_str = False
    escape = False
    for ch in repaired:
        if escape:
            escape = False
            continue
        if ch == "\\" and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]"):
            if stack and stack[-1] == ch:
                stack.pop()
    if stack:
        repaired += "".join(reversed(stack))
    return repaired


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    text = raw.strip()
    # Strip optional markdown fences around JSON
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)

    for candidate in (text, _repair_json_text(text)):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # Last-resort repair: insert '}' right before the final ']' of operations
    fixed = re.sub(r'("\s*)\]\s*}\s*$', r'\1}\n  ]\n}', _repair_json_text(text))
    try:
        parsed = json.loads(fixed)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


_GUI_INTENT_RE = re.compile(
    r"\b("
    r"click|double[\s-]click|right[\s-]click|move\s+(?:the\s+)?mouse|mouse"
    r"|scroll|hotkey|press\s+[a-z0-9+]+|keyboard|ctrl\+|shift\+|alt\+|command\+"
    r"|type\s+in\s+(?:vs\s*code|editor)|command\s+palette|quick\s+open"
    r")\b",
    re.IGNORECASE,
)


def looks_like_gui_request(text: str) -> bool:
    """Returns True when the request asks for physical mouse/keyboard actions."""
    return bool(_GUI_INTENT_RE.search(text.strip()))


def handle_project_request(
    user_text: str,
    project_dir: Path,
    provider_manager,
    confirm_fn: Optional[Callable[[str], bool]] = None,
) -> Tuple[bool, str]:
    """
    Unified natural-language handler for Project & VS Code Assistant:
    - Open project in VS Code (and continue coding task if included)
    - Physical mouse/keyboard control via gui_control (approval + FailSafe)
    - Project inspection -> plan -> diff preview -> approval -> apply -> tests
    """
    lower = user_text.strip().lower()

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

    # Route physical mouse/keyboard requests to GUI control
    if looks_like_gui_request(user_text):
        return handle_gui_request(
            user_text,
            provider_manager,
            project_dir=project_dir,
            confirm_fn=confirm_fn,
        )

    # Open in VS Code if mentioned; only return early when opening VS Code is the entire request
    if "vs code" in lower or "vscode" in lower:
        _say("Opening VS Code...")
        vs_ok, vs_msg = open_in_vscode(project_dir)
        has_extra_task = bool(
            re.search(
                r"\b(and|then|add|create|make|build|write|edit|update|modify|fix|debug|delete|remove|explain|test|refactor|implement|generate)\b",
                lower,
            )
        )
        if not has_extra_task:
            return vs_ok, vs_msg
        if not vs_ok:
            _say(vs_msg)

    # Direct shortcut: run tests / check errors
    if re.search(r"\b(run\s+tests?|test\s+(?:my\s+)?project|check\s+errors?)\b", lower):
        _say("Running tests and checks...")
        ok, cmd_str, out = detect_and_run_tests(project_dir)
        status = "Tests passed." if ok else "Tests reported errors."
        return ok, f"{status} ({cmd_str})\n{out}"

    # 1. Inspect project structure & read relevant files
    _say("I'll inspect your project first.")
    tree, file_context = collect_project_context(project_dir, user_text)
    if tree:
        found_lines = "\n".join(f"    - {entry}" for entry in tree[:20])
        _say(f"Found:\n{found_lines}")
    else:
        _say("Project folder is currently empty.")

    prompt = (
        f"Project directory: {project_dir}\n"
        f"Files found:\n" + ("\n".join(f"- {e}" for e in tree) if tree else "(empty)") + "\n\n"
        f"Relevant file contents:\n{file_context or '(none)'}\n\n"
        f"User request: {user_text}"
    )

    _say("Planning changes...")
    slow_timer = threading.Timer(
        1.0, lambda: _say("Please wait, preparing your changes...")
    )
    slow_timer.daemon = True
    slow_timer.start()
    try:
        try:
            raw, _ = provider_manager.generate(
                prompt,
                [],
                silent=True,
                system_prompt=PROJECT_AGENT_PROMPT,
                json_mode=True,
            )
        except TypeError:
            raw, _ = provider_manager.generate(
                prompt, [], silent=True, system_prompt=PROJECT_AGENT_PROMPT
            )
    finally:
        slow_timer.cancel()
    if not raw:
        return False, provider_manager.get_failure_summary()

    plan = _extract_json_obj(raw)
    if not plan:
        if '"operations"' in raw:
            return False, "The AI returned incomplete JSON. Please try again with a shorter request."
        # Fallback: treat plain-text response as explanation/answer
        return True, raw.strip()

    summary = str(plan.get("summary") or "").strip()
    explanation = str(plan.get("explanation") or "").strip()
    completion = str(plan.get("completion_message") or "Changes applied successfully.").strip()
    run_tests = bool(plan.get("run_tests"))
    operations = plan.get("operations") or []
    if not isinstance(operations, list):
        operations = []

    if summary:
        _say(summary)

    # Explanation / read-only response
    if not operations:
        return True, explanation or summary or "No file changes needed."

    # Only ask confirmation when deleting files; otherwise apply directly with no preview
    delete_paths = [
        str(op.get("path") or "").strip()
        for op in operations
        if str(op.get("action") or "").lower() == "delete"
    ]
    if delete_paths:
        target_list = ", ".join(delete_paths)
        if not _confirm(f"Delete file(s): {target_list}?"):
            return True, "Changes cancelled. No files were modified."

    # Apply operations
    applied, errors, touched_files = apply_operations(project_dir, operations, _say)

    # Visually focus VS Code, open changed files, type code live, and save
    if touched_files and sys.stdin.isatty():
        _visually_code_in_vscode(touched_files, _say)

    parts: List[str] = []
    if applied:
        parts.append(completion)
    if explanation:
        parts.append(explanation)
    if errors:
        parts.append("Errors:\n" + "\n".join(f"  - {e}" for e in errors))

    # 4. Run tests if requested by the plan
    if run_tests and applied:
        _say("Running tests...")
        t_ok, cmd_str, t_out = detect_and_run_tests(project_dir)
        t_status = "Tests passed" if t_ok else "Tests failed"
        parts.append(f"{t_status} ({cmd_str}):\n{t_out}")

    return (not errors), "\n\n".join(parts) or completion
