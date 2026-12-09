import json
from pathlib import Path

import pytest

from vndb_glossary_proxy import vndb
from vndb_glossary_proxy.glossary import Glossary

FIXTURES = Path(__file__).parent / "fixtures"


def raw(vid: str) -> list[dict]:
    return json.loads((FIXTURES / f"{vid}_characters.json").read_text(encoding="utf-8"))["results"]


@pytest.fixture
def chars():
    def load(vid: str, spoilers: int = 0):
        return vndb.parse_characters(raw(vid), vid, spoilers)

    return load


@pytest.fixture
def glossary(chars):
    def make(vid: str, **kw):
        kw.setdefault("memory", 0)
        kw.setdefault("always_include_protagonist", False)
        return Glossary(chars(vid), **kw)

    return make
