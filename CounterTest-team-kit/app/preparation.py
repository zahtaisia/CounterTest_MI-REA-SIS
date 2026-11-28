"""Shared task preparation: one LLM parse and one reference build per task."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from .sandbox import Program
from .storage import atomic_json


@dataclass
class PreparedTask:
    spec: dict
    validator: Program
    reference: Program


class PreparationCache:
    def __init__(self, root: Path):
        self.root = root
        self._ready: dict[str, PreparedTask] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, key: str, build: Callable[[Path, dict | None], Awaitable[PreparedTask]]) -> PreparedTask:
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key in self._ready:
                return self._ready[key]
            folder = self.root / key
            saved = None
            try:
                payload = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
                if payload.get("key") == key and isinstance(payload.get("spec"), dict):
                    saved = payload["spec"]
            except (OSError, ValueError, AttributeError):
                pass
            prepared = await build(folder, saved)
            atomic_json(folder / "spec.json", {"key": key, "spec": prepared.spec})
            self._ready[key] = prepared
            return prepared
