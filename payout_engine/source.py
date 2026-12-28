"""Open one incoming file and turn it into plain text lines."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Source:
    name: str
    sha256: str
    text: str
    rows: tuple[dict[str, str], ...] | None = None  # only for CSV files
    sender_domain: str | None = None


def load_source(path: Path) -> Source:
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    kind = path.suffix.lower()

    if kind == ".csv":
        table = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), strict=True) if any(row)]
        if len(table) < 2 or any(len(row) != len(table[0]) for row in table):
            raise ValueError("CSV has no data rows, or its rows don't match the header")
        header = [name.casefold() for name in table[0]]
        rows = tuple(dict(zip(header, row)) for row in table[1:])
        return Source(path.name, sha256, "\n".join(" | ".join(row) for row in table), rows=rows)

    if kind == ".json":
        text = json.loads(text)["raw_text"]
        if not isinstance(text, str):
            raise ValueError("raw_text is not text")
    elif kind != ".txt":
        raise ValueError(f"Can't read {kind or 'files without an extension'}")

    if not text.strip():
        raise ValueError("The file is empty")
    headers = text.split("\n\n", 1)[0]
    sender = re.search(r"^From:.*@([\w.-]+\w)", headers, re.IGNORECASE | re.MULTILINE)
    return Source(path.name, sha256, text, sender_domain=sender.group(1).lower() if sender else None)
