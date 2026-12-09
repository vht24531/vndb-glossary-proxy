"""On-disk cache of VNDB data and user term lists."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import vndb
from .glossary import CustomTerm, parse_terms_file

APP = "vndb-glossary-proxy"


def default_data_dir() -> Path:
    if env := os.environ.get("VGP_DATA_DIR"):
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(base) / APP
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / APP


class Store:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else default_data_dir()

    def vn_path(self, vid: str) -> Path:
        return self.root / f"{vid}.json"

    def terms_path(self, vid: str) -> Path:
        return self.root / f"{vid}.terms.txt"

    def has(self, vid: str) -> bool:
        return self.vn_path(vid).exists()

    def load(self, vid: str) -> dict:
        return json.loads(self.vn_path(vid).read_text(encoding="utf-8"))

    def save(self, vid: str, title: str, characters: list[dict]) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        p = self.vn_path(vid)
        data = {
            "vndb_id": vid,
            "title": title,
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "characters": characters,
        }
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return p

    def fetch(self, vid: str) -> dict:
        """Download from VNDB and cache. Returns the stored record."""
        info = vndb.fetch_vn(vid)
        title = info.get("alttitle") or info.get("title") or vid
        if info.get("alttitle") and info.get("title"):
            title = f"{info['title']} ({info['alttitle']})"
        chars = vndb.fetch_characters(vid)
        self.save(vid, title, chars)
        return self.load(vid)

    def get(self, vid: str, refresh: bool = False) -> dict:
        if refresh or not self.has(vid):
            return self.fetch(vid)
        return self.load(vid)

    def load_terms(self, vid: str) -> list[CustomTerm]:
        p = self.terms_path(vid)
        if not p.exists():
            return []
        return parse_terms_file(p.read_text(encoding="utf-8"))

    def list(self) -> list[dict]:
        if not self.root.exists():
            return []
        out = []
        for p in sorted(self.root.glob("v*.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(
                {
                    "vndb_id": d.get("vndb_id", p.stem),
                    "title": d.get("title", ""),
                    "characters": len(d.get("characters", [])),
                    "fetched_at": d.get("fetched_at", ""),
                    "terms": self.terms_path(p.stem).exists(),
                }
            )
        return out
