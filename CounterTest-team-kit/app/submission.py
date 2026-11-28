"""Build organizer ZIP: only verified, full .in files at the archive root."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from .storage import atomic_bytes

UPLOAD_LIMIT = 15 * 1024 * 1024


def build_submission(output: Path, entries: dict, destination: Path) -> int:
    data = io.BytesIO()
    count = 0
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for pair_id, row in sorted(entries.items()):
            result = row.get("result") or {}
            if row.get("status") != "done" or not result.get("found") or not result.get("verified") or result.get("unvalidated"):
                continue
            if not re.fullmatch(r"[0-9]{1,16}-[0-9]{1,16}", pair_id):
                raise ValueError(f"Invalid contest pair ID: {pair_id}")
            raw = (output / "tests" / f"{pair_id}.in").read_bytes()
            if not raw or hashlib.sha256(raw).hexdigest() != result.get("inputSha256"):
                raise ValueError(f"Missing or changed full countertest: {pair_id}")
            # Fixed metadata gives a stable archive digest and idempotency key on resume.
            info = zipfile.ZipInfo(f"{pair_id}.in", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
            count += 1
    if not count:
        destination.unlink(missing_ok=True)
        return 0
    if data.tell() > UPLOAD_LIMIT:
        raise ValueError("Submission ZIP exceeds the organizer's 15 MiB upload limit")
    atomic_bytes(destination, data.getvalue())
    return count
