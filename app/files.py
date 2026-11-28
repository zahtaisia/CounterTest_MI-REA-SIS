"""Извлечение текста из загруженных файлов (условие: txt/md/pdf/docx; код: любой текст)."""
from __future__ import annotations

import io


class FileError(Exception):
    pass


def extract_text(filename: str, data: bytes) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise FileError("Для PDF установите pypdf (pip install pypdf)")
        return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    if ext == "docx":
        try:
            from docx import Document
        except ImportError:
            raise FileError("Для DOCX установите python-docx (pip install python-docx)")
        return "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    for enc in ("utf-8", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise FileError("Не удалось прочитать файл как текст")
