"""
=============================================================================
File System Control Module
=============================================================================
Provides safe, cross-platform file and folder management for Terminal AI
Chatbot:
- Create, rename, and delete files
- Create folders
- Move and copy files/folders
- Search for files
- Read TXT, PDF (via optional pypdf/PyPDF2), and code files
- Organize Downloads (with dry-run preview & collision-safe moves)
=============================================================================
"""

import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Dict, List, Optional, Tuple


SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".cache",
}

DOWNLOAD_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "Images": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".tiff"),
    "Documents": (
        ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".csv",
        ".xls", ".xlsx", ".ppt", ".pptx", ".md", ".epub",
    ),
    "Audio": (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma"),
    "Video": (".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv"),
    "Archives": (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"),
    "Code": (
        ".py", ".js", ".ts", ".jsx", ".tsx", ".c", ".cpp", ".h", ".hpp",
        ".java", ".go", ".rs", ".rb", ".php", ".html", ".css", ".json",
        ".yaml", ".yml", ".xml", ".sql", ".sh", ".bat", ".ps1",
    ),
    "Installers": (".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage"),
}

TEMP_SUFFIXES = (".crdownload", ".part", ".tmp", ".download")


def _get_home() -> Path:
    try:
        return Path.home()
    except RuntimeError:
        import tempfile
        return Path(os.environ.get("HOME") or tempfile.gettempdir())


def resolve_path(raw: str, base_dir: Optional[Path] = None) -> Path:
    """Resolves user path input safely, expanding ~ and common home folders."""
    cleaned = raw.strip().strip("\"'")
    if not cleaned:
        return base_dir or Path.cwd()

    # Friendly shorthand: desktop/foo, downloads/bar, documents/baz
    lower = cleaned.lower().replace("\\", "/")
    home = _get_home()
    for folder_key, actual_name in (
        ("desktop", "Desktop"),
        ("downloads", "Downloads"),
        ("documents", "Documents"),
    ):
        if lower == folder_key:
            return home / actual_name
        if lower.startswith(folder_key + "/"):
            rest = cleaned[len(folder_key) + 1 :]
            return home / actual_name / rest

    p = Path(cleaned).expanduser()
    if not p.is_absolute():
        p = (base_dir or Path.cwd()) / p
    return p


def _unique_destination(dest: Path) -> Path:
    """Returns a non-colliding file path like 'name (1).ext' if dest exists."""
    if not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def create_file(raw_path: str, content: str = "") -> Tuple[bool, str]:
    target = resolve_path(raw_path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return True, f"Created file: {target}"
    except OSError as err:
        return False, f"Failed to create file '{target}': {err}"


def create_folder(raw_path: str) -> Tuple[bool, str]:
    target = resolve_path(raw_path)
    try:
        target.mkdir(parents=True, exist_ok=True)
        return True, f"Created folder: {target}"
    except OSError as err:
        return False, f"Failed to create folder '{target}': {err}"


def rename_entry(raw_src: str, raw_new_name: str) -> Tuple[bool, str]:
    src = resolve_path(raw_src)
    if not src.exists():
        return False, f"Not found: {src}"
    cleaned_new = raw_new_name.strip().strip("\"'")
    if not cleaned_new:
        return False, "New name cannot be empty."

    if "/" in cleaned_new or "\\" in cleaned_new:
        dst = resolve_path(cleaned_new)
    else:
        dst = src.parent / cleaned_new

    if dst.exists():
        return False, f"Destination already exists: {dst}"
    try:
        src.rename(dst)
        return True, f"Renamed:\n  {src}\n  -> {dst}"
    except OSError as err:
        return False, f"Failed to rename '{src}': {err}"


def delete_entry(raw_path: str) -> Tuple[bool, str]:
    target = resolve_path(raw_path)
    if not target.exists():
        return False, f"Not found: {target}"
    try:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
            return True, f"Deleted folder: {target}"
        target.unlink()
        return True, f"Deleted file: {target}"
    except OSError as err:
        return False, f"Failed to delete '{target}': {err}"


def move_entry(raw_src: str, raw_dst: str) -> Tuple[bool, str]:
    src = resolve_path(raw_src)
    if not src.exists():
        return False, f"Not found: {src}"
    dst = resolve_path(raw_dst)
    if dst.exists() and dst.is_dir():
        final_dst = _unique_destination(dst / src.name)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        final_dst = dst
    try:
        shutil.move(str(src), str(final_dst))
        return True, f"Moved:\n  {src}\n  -> {final_dst}"
    except OSError as err:
        return False, f"Failed to move '{src}': {err}"


def copy_entry(raw_src: str, raw_dst: str) -> Tuple[bool, str]:
    src = resolve_path(raw_src)
    if not src.exists():
        return False, f"Not found: {src}"
    dst = resolve_path(raw_dst)
    if dst.exists() and dst.is_dir():
        final_dst = _unique_destination(dst / src.name)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        final_dst = dst
    try:
        if src.is_dir():
            shutil.copytree(str(src), str(final_dst))
        else:
            shutil.copy2(str(src), str(final_dst))
        return True, f"Copied:\n  {src}\n  -> {final_dst}"
    except OSError as err:
        return False, f"Failed to copy '{src}': {err}"


def search_files(
    query: str,
    raw_root: Optional[str] = None,
    limit: int = 30,
) -> List[Path]:
    """Searches for files/folders matching query (substring or glob) under root."""
    needle = query.strip()
    if not needle:
        return []
    root = resolve_path(raw_root) if raw_root else Path.cwd()
    if not root.exists() or not root.is_dir():
        return []

    is_glob = any(ch in needle for ch in ("*", "?", "["))
    needle_lower = needle.lower()
    matches: List[Path] = []

    try:
        import fnmatch

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            ]
            for name in filenames + dirnames:
                name_lower = name.lower()
                matched = (
                    fnmatch.fnmatch(name_lower, needle_lower)
                    if is_glob
                    else (needle_lower in name_lower)
                )
                if matched:
                    matches.append(Path(dirpath) / name)
                    if len(matches) >= limit:
                        return matches
    except OSError:
        pass
    return matches


def _read_pdf_text(path: Path, max_chars: int = 8000) -> Tuple[bool, str]:
    """Reads text from a PDF using optional pypdf or PyPDF2."""
    reader_cls = None
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name, fromlist=["PdfReader"])
            reader_cls = getattr(mod, "PdfReader", None)
            if reader_cls is not None:
                break
        except ImportError:
            continue

    if reader_cls is None:
        return (
            False,
            "PDF reading requires 'pypdf'. Install it with:\n"
            "  python -m pip install pypdf",
        )

    try:
        reader = reader_cls(str(path))
        chunks: List[str] = []
        total_len = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            if text:
                chunks.append(text)
                total_len += len(text)
                if total_len >= max_chars:
                    break
        combined = "\n\n".join(chunks).strip()
        if not combined:
            return True, f"(No extractable text found in PDF: {path})"
        if len(combined) > max_chars:
            combined = combined[:max_chars] + "\n...[truncated]..."
        return True, combined
    except Exception as err:
        return False, f"Failed to read PDF '{path}': {err}"


def read_any_file(raw_path: str, max_chars: int = 8000) -> Tuple[bool, str]:
    """Reads TXT, code, config, markdown, or PDF files safely."""
    target = resolve_path(raw_path)
    if not target.exists() or not target.is_file():
        return False, f"File not found: {target}"

    if target.suffix.lower() == ".pdf":
        return _read_pdf_text(target, max_chars=max_chars)

    try:
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = target.read_text(encoding="latin-1", errors="replace")
    except OSError as err:
        return False, f"Failed to read '{target}': {err}"

    if not content:
        return True, f"(File is empty: {target})"
    if len(content) > max_chars:
        content = content[:max_chars] + "\n...[truncated]..."
    return True, content


def _categorize_extension(ext: str) -> str:
    lower_ext = ext.lower()
    for category, exts in DOWNLOAD_CATEGORIES.items():
        if lower_ext in exts:
            return category
    return "Others"


def plan_organize_downloads(
    raw_dir: Optional[str] = None,
) -> Tuple[Optional[Path], List[Tuple[Path, Path, str]]]:
    """Builds a safe move plan for top-level files inside Downloads."""
    target_dir = resolve_path(raw_dir) if raw_dir else (_get_home() / "Downloads")
    if not target_dir.exists() or not target_dir.is_dir():
        return None, []

    plan: List[Tuple[Path, Path, str]] = []
    try:
        entries = sorted(target_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return target_dir, []

    for entry in entries:
        if not entry.is_file():
            continue
        if entry.name.startswith("."):
            continue
        if entry.suffix.lower() in TEMP_SUFFIXES:
            continue
        category = _categorize_extension(entry.suffix)
        dest_dir = target_dir / category
        dest_path = _unique_destination(dest_dir / entry.name)
        plan.append((entry, dest_path, category))
    return target_dir, plan


def organize_downloads(
    raw_dir: Optional[str] = None,
    plan: Optional[List[Tuple[Path, Path, str]]] = None,
) -> Tuple[bool, str]:
    """Moves top-level files in Downloads into category subfolders."""
    if plan is None:
        target_dir, plan = plan_organize_downloads(raw_dir)
    else:
        target_dir = resolve_path(raw_dir) if raw_dir else (_get_home() / "Downloads")

    if target_dir is None or not target_dir.exists():
        return False, f"Downloads folder not found: {target_dir}"
    if not plan:
        return True, f"No files to organize in: {target_dir}"

    moved = 0
    counts: Dict[str, int] = {}
    errors: List[str] = []
    for src, dst, category in plan:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            final_dst = _unique_destination(dst)
            shutil.move(str(src), str(final_dst))
            moved += 1
            counts[category] = counts.get(category, 0) + 1
        except OSError as err:
            errors.append(f"{src.name}: {err}")

    summary_parts = [f"{cat}: {cnt}" for cat, cnt in sorted(counts.items())]
    msg = f"Organized {moved} file(s) in {target_dir}\n  " + ", ".join(summary_parts)
    if errors:
        msg += "\nErrors:\n  - " + "\n  - ".join(errors[:5])
    return (moved > 0 or not errors), msg


_FS_INTENT_RE = re.compile(
    r"\b("
    r"create\s+(?:a\s+)?(?:folder|directory|dir|file)"
    r"|make\s+(?:a\s+)?(?:folder|directory|dir|file)"
    r"|new\s+(?:folder|directory|file)"
    r"|rename\s+"
    r"|delete\s+(?:the\s+)?(?:file|folder|directory|dir)"
    r"|remove\s+(?:the\s+)?(?:file|folder|directory|dir)"
    r"|move\s+.+\s+to\s+"
    r"|copy\s+.+\s+to\s+"
    r"|search\s+(?:for\s+)?(?:files?|folder)"
    r"|find\s+(?:files?|folder)"
    r"|read\s+(?:the\s+)?(?:file|pdf|txt|code)"
    r"|open\s+and\s+read\s+"
    r"|organize\s+(?:my\s+)?downloads"
    r"|clean\s+up\s+(?:my\s+)?downloads"
    r")\b",
    re.IGNORECASE,
)


def looks_like_fs_intent(text: str) -> bool:
    """Fast local check so normal chat questions never trigger an extra LLM call."""
    return bool(_FS_INTENT_RE.search(text.strip()))


_FS_PARSE_PROMPT = (
    "You are a file-system command parser. Convert the user's request into a single "
    "JSON object with no markdown fences and no extra text.\n"
    "Allowed actions:\n"
    '  {"action":"create_folder","path":"..."}\n'
    '  {"action":"create_file","path":"...","content":"..."}\n'
    '  {"action":"rename","src":"...","dst":"..."}\n'
    '  {"action":"delete","path":"..."}\n'
    '  {"action":"move","src":"...","dst":"..."}\n'
    '  {"action":"copy","src":"...","dst":"..."}\n'
    '  {"action":"search","query":"...","root":""}\n'
    '  {"action":"read","path":"..."}\n'
    '  {"action":"organize_downloads","root":""}\n'
    '  {"action":"none"}\n'
    "Return {\"action\":\"none\"} if the request is a general question or asks for "
    "explanation rather than actually performing a file-system operation."
)


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    text = raw.strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _display_path(target: Path) -> str:
    """Formats paths under Desktop/Downloads/Documents concisely."""
    home = _get_home()
    try:
        rel = target.resolve().relative_to(home.resolve())
        rel_posix = rel.as_posix()
        for folder in ("Desktop", "Downloads", "Documents"):
            if rel_posix == folder or rel_posix.startswith(folder + "/"):
                return rel_posix
    except Exception:
        pass
    return str(target)


def try_handle_fs_request(
    user_text: str,
    provider_manager,
    confirm_fn: Optional[Callable[[str], bool]] = None,
    force_parse: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    If user_text asks for a real file-system action, parses it via the AI
    provider, announces the action, asks confirmation for destructive actions,
    executes it, and returns (handled=True, message). Returns (False, None) otherwise.
    When force_parse=True (inside File System Control mode), always asks the AI
    to interpret the request even if it uses casual phrasing.
    """
    if not force_parse and not looks_like_fs_intent(user_text):
        return False, None

    prompt = f"Current directory: {Path.cwd()}\nOS: {os.name}\nRequest: {user_text}"
    raw, _ = provider_manager.generate(
        prompt, [], silent=True, system_prompt=_FS_PARSE_PROMPT
    )
    if not raw:
        return False, None

    spec = _extract_json_obj(raw)
    if not spec:
        return False, None

    action = str(spec.get("action") or "none").strip().lower()
    if action == "none":
        return False, None

    def _announce(text: str) -> None:
        print(f"\nAI: {text}", flush=True)

    def _confirm(prompt_msg: str) -> bool:
        if confirm_fn is not None:
            return confirm_fn(prompt_msg)
        try:
            ans = input(f"{prompt_msg} [y/N]: ").strip().lower()
            return ans in ("y", "yes")
        except (KeyboardInterrupt, EOFError):
            print()
            return False

    if action == "create_folder":
        target = resolve_path(str(spec.get("path") or ""))
        _announce(f"I will create {_display_path(target)}.")
        ok, msg = create_folder(str(target))
        return True, ("Folder created successfully." if ok else msg)

    if action == "create_file":
        target = resolve_path(str(spec.get("path") or ""))
        _announce(f"I will create {_display_path(target)}.")
        ok, msg = create_file(str(target), str(spec.get("content") or ""))
        return True, ("File created successfully." if ok else msg)

    if action == "rename":
        src = resolve_path(str(spec.get("src") or ""))
        dst_raw = str(spec.get("dst") or "")
        _announce(f"I will rename {_display_path(src)} to {dst_raw}.")
        ok, msg = rename_entry(str(src), dst_raw)
        return True, ("Renamed successfully." if ok else msg)

    if action == "delete":
        target = resolve_path(str(spec.get("path") or ""))
        if not target.exists():
            return True, f"Not found: {_display_path(target)}"
        _announce(f"I will delete {_display_path(target)}.")
        if not _confirm(f"Delete '{_display_path(target)}'?"):
            return True, "Delete cancelled."
        ok, msg = delete_entry(str(target))
        return True, ("Deleted successfully." if ok else msg)

    if action == "move":
        src = resolve_path(str(spec.get("src") or ""))
        dst = resolve_path(str(spec.get("dst") or ""))
        _announce(f"I will move {_display_path(src)} to {_display_path(dst)}.")
        ok, msg = move_entry(str(src), str(dst))
        return True, ("Moved successfully." if ok else msg)

    if action == "copy":
        src = resolve_path(str(spec.get("src") or ""))
        dst = resolve_path(str(spec.get("dst") or ""))
        _announce(f"I will copy {_display_path(src)} to {_display_path(dst)}.")
        ok, msg = copy_entry(str(src), str(dst))
        return True, ("Copied successfully." if ok else msg)

    if action == "search":
        query = str(spec.get("query") or "")
        root = str(spec.get("root") or "") or None
        _announce(f"I will search for '{query}'.")
        found = search_files(query, raw_root=root)
        if not found:
            return True, f"No files found matching '{query}'."
        lines = [f"Found {len(found)} match(es):"] + [f"  - {p}" for p in found]
        return True, "\n".join(lines)

    if action == "read":
        target_str = str(spec.get("path") or "")
        target = resolve_path(target_str)
        _announce(f"I will read {_display_path(target)}.")
        ok, content = read_any_file(str(target))
        header = f"Contents of {_display_path(target)}:\n" + ("-" * 44)
        return True, (f"{header}\n{content}" if ok else content)

    if action == "organize_downloads":
        root = str(spec.get("root") or "") or None
        target_dir, plan = plan_organize_downloads(root)
        if target_dir is None or not target_dir.exists():
            return True, f"Downloads folder not found: {target_dir}"
        if not plan:
            return True, f"No files to organize in: {_display_path(target_dir)}"
        _announce(f"I will organize {_display_path(target_dir)}.")
        preview_lines = [f"Planned moves in {_display_path(target_dir)} ({len(plan)} file(s)):"]
        counts: Dict[str, int] = {}
        for _, _, cat in plan:
            counts[cat] = counts.get(cat, 0) + 1
        for cat, cnt in sorted(counts.items()):
            preview_lines.append(f"  - {cat}: {cnt} file(s)")
        print("\n" + "\n".join(preview_lines) + "\n")
        if not _confirm("Proceed with organizing Downloads?"):
            return True, "Organize Downloads cancelled."
        ok, msg = organize_downloads(root, plan=plan)
        return True, msg

    return False, None
