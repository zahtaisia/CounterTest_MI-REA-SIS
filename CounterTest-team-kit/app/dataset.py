"""Import statement.md + author solution + arbitrary number of buggy solutions."""
from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

LANGUAGES = {".py": "python", ".cpp": "cpp", ".java": "java", ".js": "js", ".go": "go"}


@dataclass
class Solution:
    id: str
    language: str
    code: str


@dataclass
class Task:
    id: str
    statement: str
    reference_language: str
    reference_code: str
    solutions: list[Solution]

    @property
    def statement_hash(self) -> str:
        return hashlib.sha256(self.statement.encode("utf-8")).hexdigest()


def load_dataset(source: Path) -> list[Task]:
    """Read a ZIP without extracting paths, or the equivalent directory tree."""
    blobs = {}
    if source.is_dir():
        for path in source.rglob("*"):
            if path.is_file() and not path.is_symlink() and (path.name == "statement.md" or path.suffix in LANGUAGES):
                blobs[path.relative_to(source).as_posix()] = path.read_bytes()
    else:
        with zipfile.ZipFile(source) as archive:
            total = 0
            for info in archive.infolist():
                path = Path(info.filename)
                if info.is_dir() or "__MACOSX" in path.parts:
                    continue
                if path.is_absolute() or ".." in path.parts or "\\" in info.filename:
                    raise ValueError("Unsafe dataset ZIP path")
                if path.name != "statement.md" and path.suffix not in LANGUAGES:
                    continue
                total += info.file_size
                if total > 100 * 1024 * 1024 or info.file_size > 5 * 1024 * 1024:
                    raise ValueError("Dataset exceeds the source size limit")
                if info.filename in blobs:
                    raise ValueError(f"Duplicate ZIP entry: {info.filename}")
                blobs[info.filename] = archive.read(info)
    tasks = []
    seen = set()
    for name, raw in sorted(blobs.items()):
        path = Path(name)
        if path.name != "statement.md":
            continue
        task_id = path.parent.name
        if not re.fullmatch(r"[0-9]{1,16}", task_id) or task_id in seen:
            raise ValueError(f"Expected a unique numeric task directory: {task_id}")
        seen.add(task_id)
        refs = []
        solutions = []
        for candidate, code in blobs.items():
            cp = Path(candidate)
            if cp.parent != path.parent or cp.suffix not in LANGUAGES:
                continue
            text = code.decode("utf-8-sig")
            if cp.stem == f"{task_id}-correct":
                refs.append((LANGUAGES[cp.suffix], text))
            else:
                match = re.fullmatch(re.escape(task_id) + r"-([0-9]{1,16})", cp.stem)
                if match:
                    solutions.append(Solution(match[1], LANGUAGES[cp.suffix], text))
        if len(refs) != 1 or not solutions or len({s.id for s in solutions}) != len(solutions):
            raise ValueError(f"Task {task_id}: expected one author solution and unique buggy solution IDs")
        lang, code = refs[0]
        tasks.append(Task(task_id, raw.decode("utf-8-sig"), lang, code,
                          sorted(solutions, key=lambda s: int(s.id))))
    if not tasks:
        raise ValueError("No tasks found: expected NUMBER/statement.md and NUMBER/NUMBER-correct.ext")
    return sorted(tasks, key=lambda t: int(t.id))


def samples(statement: str) -> list[tuple[str, str]]:
    blocks = re.findall(r"\*\*(Ввод|Вывод|Input|Output)\*\*\s*```[^\n]*\n(.*?)```", statement, re.S | re.I)
    pairs = []
    pending = None
    for label, text in blocks:
        if label.lower() in ("ввод", "input"):
            pending = text
        elif pending is not None:
            pairs.append((pending, text))
            pending = None
    return pairs
