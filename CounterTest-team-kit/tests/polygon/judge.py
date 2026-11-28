"""Независимая проверка: судья знает верное решение и ограничения, агент — нет."""
from __future__ import annotations

import tempfile
from pathlib import Path

from app import sandbox
from app.checker import compare
from app.config import settings


class Judge:
    def __init__(self, task: dict, workdir: Path | None = None):
        self.task = task
        wd = workdir or Path(tempfile.mkdtemp(prefix="polygon_"))
        self.buggy = sandbox.build(task["lang"], task["buggy"], wd, f"{task['id']}_buggy")
        self.correct = sandbox.build("python", task["correct"], wd, f"{task['id']}_ok")

    @property
    def tle_timeout(self) -> float:        # тот же запас, что и у агента
        return settings.default_time_limit_s * settings.tle_factor + settings.tle_grace_s

    def verdict(self, inp: str) -> str:
        """OK | WA | RE | TLE | ERROR (эталон не справился) для неверного решения на тесте inp."""
        ok = self.correct.run(inp, 60.0)
        if ok.status != "ok":
            return "ERROR"
        b = self.buggy.run(inp, self.tle_timeout)
        if b.status == "tle":
            return "TLE"
        if b.status == "re":
            return "RE"
        return "OK" if compare(ok.stdout, b.stdout) else "WA"

    def witness_text(self) -> str | None:
        w = self.task["witness"]
        return w() if callable(w) else w
