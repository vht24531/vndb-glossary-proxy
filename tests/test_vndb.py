import pytest

from vndb_glossary_proxy import vndb


@pytest.mark.parametrize(
    "value,expected",
    [
        ("v17", "v17"),
        ("V17", "v17"),
        ("17", "v17"),
        (" v0017 ", "v17"),
        ("https://vndb.org/v11928", "v11928"),
        ("https://vndb.org/v11928/", "v11928"),
    ],
)
def test_normalize_vid(value, expected):
    assert vndb.normalize_vid(value) == expected


@pytest.mark.parametrize("value", ["", "c123", "vabc", "v12x"])
def test_normalize_vid_rejects(value):
    with pytest.raises(ValueError):
        vndb.normalize_vid(value)


def test_roles_are_not_swapped(chars):
    by_name = {c.name: c for c in chars("v11928")}
    # VNDB: "main" = protagonist, "primary" = main character.
    assert by_name["Fukamachi Satoru"].role == "main"
    assert by_name["Asakura Satsuki"].role == "primary"
    assert by_name["Fukamachi Katsunori"].role == "side"


def test_sorted_protagonist_first(chars):
    cs = chars("v11928")
    assert cs[0].name == "Fukamachi Satoru"
    roles = [vndb.ROLE_ORDER[c.role] for c in cs]
    assert roles == sorted(roles)


def test_gender_mapping():
    base = {"id": "c1", "name": "A B", "original": "あ い", "vns": [{"id": "v1", "role": "side"}]}

    def g(**kw):
        return vndb.parse_character({**base, **kw}, "v1").gender_label

    assert g(gender=["f", "f"]) == "female, she/her"
    assert g(gender=["o", "o"]) == "non-binary, they/them"
    assert g(gender=["a", "a"]) is None
    assert g(gender=None, sex=["m", "m"]) == "male, he/him"
    assert g(gender=None, sex=["b", "b"]) is None


def test_spoiler_gender_only_with_spoilers():
    r = {
        "id": "c1",
        "name": "A B",
        "original": "あ い",
        "gender": ["f", "m"],
        "vns": [{"id": "v1", "role": "primary", "spoiler": 0}],
    }
    assert vndb.parse_character(r, "v1", 0).gender == "f"
    assert vndb.parse_character(r, "v1", 2).gender == "m"


def test_spoiler_characters_hidden():
    r = {
        "id": "c1",
        "name": "A",
        "original": "あ",
        "vns": [{"id": "v1", "role": "side", "spoiler": 2}],
    }
    assert vndb.parse_character(r, "v1", 0) is None
    assert vndb.parse_character(r, "v1", 2) is not None


def test_traits_filtered(chars):
    c = {c.name: c for c in chars("v48121")}["Tamatsukuri Kaguya"]
    assert "Blunt" in c.personality
    assert "Sexual Submissive" not in c.personality  # sexual traits dropped
    assert "Daughter" in c.relations
    assert "Student" not in c.relations  # irrelevant role noise dropped


def test_role_keywords_match_whole_words():
    r = {
        "id": "c1",
        "name": "A",
        "original": "あ",
        "vns": [{"id": "v1", "role": "side"}],
        "traits": [
            {"name": "Kingpin", "group_name": "Role", "spoiler": 0},
            {"name": "Personal Maid", "group_name": "Role", "spoiler": 0},
            {"name": "Older Sister", "group_name": "Role", "spoiler": 0},
        ],
    }
    c = vndb.parse_character(r, "v1")
    assert c.relations == ["Older Sister"] or "Older Sister" in c.relations
    assert "Personal Maid" in c.relations


def test_fetch_characters_paginates(monkeypatch):
    pages = {
        1: {"results": [{"id": "c1"}], "more": True},
        2: {"results": [{"id": "c2"}], "more": False},
    }
    seen = []

    def fake_post(endpoint, payload, **kw):
        seen.append(payload["page"])
        return pages[payload["page"]]

    monkeypatch.setattr(vndb, "_post", fake_post)
    assert [c["id"] for c in vndb.fetch_characters("v1")] == ["c1", "c2"]
    assert seen == [1, 2]
