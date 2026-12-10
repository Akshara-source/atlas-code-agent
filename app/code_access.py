import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Tuple
from dotenv import load_dotenv

load_dotenv()

SNAPSHOT_DIR = os.getenv("SNAPSHOT_DIR", "")

SEARCH_EXTENSIONS = tuple(
    e.strip().lower()
    for e in os.getenv("SEARCH_EXTENSIONS", ".java,.ts,.tsx,.json").split(",")
    if e.strip()
)

SKIP_DIRS = {
    ".git",
    "node_modules",
    "bin",
    "obj",
    "dist",
    ".angular",
    "packages",
    "TestResults",
}

MAX_TOOL_OUTPUT_CHARS = int(os.getenv("MAX_TOOL_OUTPUT_CHARS", 12000))
MAX_READ_LINES = int(os.getenv("MAX_READ_LINES", 120))


def snapshot_root() -> Path:
    if not SNAPSHOT_DIR:
        raise RuntimeError("SNAPSHOT_DIR is not set in .env")
    root = Path(SNAPSHOT_DIR).resolve()
    if not root.is_dir():
        raise RuntimeError(f"SNAPSHOT_DIR does not exist: {root}")
    return root


def can_access_snapshot() -> Tuple[bool, str]:
    try:
        snapshot_root()
        return True, ""

    except Exception as e:
        return False, str(e)


def _safe_path(rel_path: str) -> Path:
    root = snapshot_root()
    p = (root / rel_path.replace("\\", "/").lstrip("/")).resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"Path is outside the snapshot: {rel_path}")
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    return p


def _rel(p: Path) -> str:
    return p.relative_to(snapshot_root()).as_posix()


# preventing huge tool response
def _clip(text: str) -> str:
    if len(text) <= MAX_TOOL_OUTPUT_CHARS:
        return text
    return (
        text[:MAX_TOOL_OUTPUT_CHARS]
        + "\n<TRUNCATED: output too long. Narrow the search or read fewer lines.>"
    )


# app level cache to avoid repeated disk access
@lru_cache(maxsize=1)
def _all_files() -> List[str]:
    root = snapshot_root()
    files: List[str] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

        for f in filenames:
            if f.lower().endswith(SEARCH_EXTENSIONS):
                files.append(_rel(Path(dirpath) / f))

    return files


@lru_cache(maxsize=256)
def _read_lines(rel_path: str) -> List[str]:

    return (
        _safe_path(rel_path)
        .read_text(encoding="utf-8-sig", errors="replace")
        .splitlines()
    )


#  tools logic 


def find_files(name_part: str, max_results: int = 40) -> str:
    needle = name_part.lower().strip()
    hits = [f for f in _all_files() if needle in f.lower().rsplit("/", 1)[-1]]
    if not hits:
        return f"No files whose name contains '{name_part}'."
    more = f"\n... {len(hits) - max_results} more" if len(hits) > max_results else ""
    return _clip("\n".join(hits[:max_results]) + more)


def search_code(text: str, path_contains: Optional[str] = None, max_results: int = 40) -> str:
    root = snapshot_root()
    results: List[str] = []
    git = shutil.which("git")
    out = None

    if git and (root / ".git").exists():
        cmd = [git, "-C", str(root), "grep", "-n", "-i", "-F", "-I", "-e", text, "--"]
        cmd += [f"*{ext}" for ext in SEARCH_EXTENSIONS]
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if out.returncode not in (0,1,):  # 1 = no matches; anything else = git not usable here
            out = None

    if out is not None:
        for line in out.stdout.splitlines():
            if (
                path_contains
                and path_contains.lower() not in line.split(":", 1)[0].lower()
            ):
                continue
            results.append(line)
            if len(results) >= max_results:
                break

    else:
        needle = text.lower()
        for f in _all_files():
            if path_contains and path_contains.lower() not in f.lower():
                continue

            for i, line in enumerate(_read_lines(f), 1):
                if needle in line.lower():
                    results.append(f"{f}:{i}:{line}")

                    if len(results) >= max_results:
                        break

            if len(results) >= max_results:
                break

    if not results:
        return f"No matches for '{text}'" + (
            f" in paths containing '{path_contains}'." if path_contains else "."
        )
    trimmed = [r if len(r) <= 300 else r[:300] + " ..." for r in results]
    more = (
        f"\n<Showing first {max_results} matches. Use path_contains to narrow.>"
        if len(results) >= max_results
        else ""
    )

    return _clip("\n".join(trimmed) + more)


def read_file(rel_path: str, from_line: int = 1, to_line: int = 200) -> str:
    lines = _read_lines(rel_path)
    from_line = max(1, from_line)
    asked = to_line
    to_line = min(len(lines), max(from_line, to_line), from_line + MAX_READ_LINES - 1)
    note = (
        f"\n<Only {MAX_READ_LINES} lines per call. Use search_code or read_method to find the exact part.>"
        if asked > to_line and to_line < len(lines)
        else ""
    )
    body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(from_line, to_line + 1))
    return _clip(
        f"{rel_path} (lines {from_line}-{to_line} of {len(lines)})\n{body}{note}"
    )


_DECL_WORDS = r"(export|default|public|private|protected|internal|override|virtual|static|async|abstract|sealed|partial|new|readonly)"


def read_method(rel_path: str, method_name: str) -> str:
    lines = _read_lines(rel_path)
    name = re.escape(method_name)
    decl = re.compile(
        rf"^\s*((\[.*\]\s*)?({_DECL_WORDS}\s+)+[\w<>\[\],.?\s]*\b{name}\s*[(<]"  # C# method
        rf"|({_DECL_WORDS}\s+)*(class|interface|enum)\s+{name}\b"  # class
        rf"|({_DECL_WORDS}\s+)*(get\s+|set\s+)?{name}\s*\(.*\)\s*(:\s*[^={{]+)?\{{?\s*$"  # TS method
        rf"|(?!(?:return|new|throw|else|await|yield|case)\b)[\w<>\[\],.?]+\s+{name}\s*\((?!.*;\s*$))"  # Java method without modifier
    )

    starts = [i for i, l in enumerate(lines) if decl.search(l)]
    if not starts:
        return (f"No method or class '{method_name}' found in {rel_path}. Try search_code.")
    parts: List[str] = []
    for s in starts[:5]:
        e = _block_end(lines, s)
        a = s
        while a > 0 and lines[a - 1].strip().startswith(("[", "@")):
            a -= 1
        parts.append(f"--- {rel_path} lines {a + 1}-{e + 1} ---\n"+ "\n".join(f"{i + 1}: {lines[i]}" for i in range(a, e + 1)))
    return _clip("\n".join(parts))


def _block_end(lines: List[str], start: int) -> int:
    depth, opened = 0, False
    for i in range(start, min(len(lines), start + 3000)):
        code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//.*$', "", lines[i])
        if (
            not opened
            and "=>" in code
            and "{" not in code
            and code.rstrip().endswith(";")
        ):
            return i

        for ch in code:
            if ch == "{":
                depth += 1
                opened = True

            elif ch == "}":
                depth -= 1

        if opened and depth <= 0:
            return i

    return min(len(lines) - 1, start + 200)
