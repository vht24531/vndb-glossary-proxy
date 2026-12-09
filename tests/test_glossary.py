import pytest

from vndb_glossary_proxy.glossary import (
    Glossary,
    name_terms,
    parse_terms_file,
    render_selection,
)


def names(sel):
    return [c.name for c in sel.characters]


def test_name_terms_split_family_and_given(chars):
    satsuki = {c.name: c for c in chars("v11928")}["Asakura Satsuki"]
    terms = {(t.ja, t.en, t.kind) for t in name_terms(satsuki)}
    assert ("朝倉さつき", "Asakura Satsuki", "full") in terms
    assert ("朝倉", "Asakura", "family") in terms
    assert ("さつき", "Satsuki", "given") in terms


def test_foreign_names_use_first_part_only(chars):
    illya = {c.name: c for c in chars("v11")}["Illyasviel von Einzbern"]
    terms = {(t.ja, t.kind) for t in name_terms(illya)}
    assert ("イリヤスフィール", "given") in terms
    assert ("イリヤ", "alias") in terms
    assert not any(t[0] == "フォン" for t in terms)


@pytest.mark.parametrize(
    "line,expected",
    [
        ("さつき「悟くん、おはよう」", {"Asakura Satsuki", "Fukamachi Satoru"}),
        ("朝倉さんが来た。", {"Asakura Satsuki"}),
        ("今日はいい天気だね。", set()),
        ("鈴ちゃん、待って！", {"Miyahara Suzu"}),
    ],
)
def test_match_partial_names(glossary, line, expected):
    assert set(names(glossary("v11928").match(line))) == expected


def test_single_kanji_name_needs_honorific(glossary):
    g = glossary("v48121")
    # 灯 (Akari) is also "lamp"; 姫 (Hime) is also "princess".
    assert names(g.match("灯を消して。")) == []
    assert names(g.match("お姫様みたい")) == []
    assert set(names(g.match("姫ちゃん、灯さん"))) == {"Hoshida Hime", "Nunose Akari"}


def test_match_ignores_whitespace_inside_names(glossary):
    assert names(glossary("v11928").match("朝倉　さつきです")) == ["Asakura Satsuki"]


def test_katakana_alias_matches(glossary):
    assert "Archer" in names(glossary("v11").match("アーチャー、下がれ"))
    assert "Illyasviel von Einzbern" in names(glossary("v11").match("イリヤ「お兄ちゃん」"))


def test_memory_keeps_recent_characters(chars):
    g = Glossary(chars("v11928"), memory=2, always_include_protagonist=False)
    assert names(g.select("さつき「おはよう」")) == ["Asakura Satsuki"]
    assert names(g.select("「うん」")) == ["Asakura Satsuki"]
    assert names(g.select("「そうだね」")) == ["Asakura Satsuki"]
    assert names(g.select("「…」")) == []  # fell out of the 2-line window


def test_protagonist_always_included(chars):
    g = Glossary(chars("v11928"), memory=0, always_include_protagonist=True)
    assert names(g.select("「いい天気」")) == ["Fukamachi Satoru"]


def test_render_contains_only_selected(glossary):
    g = glossary("v11928")
    block = render_selection(g.match("さつき「おはよう」"))
    assert "Asakura Satsuki (female, she/her)" in block
    assert "さつき = Satsuki (given name)" in block
    assert "Miyahara" not in block


def test_render_empty_selection_is_empty(glossary):
    assert render_selection(glossary("v11928").match("天気")) == ""


def test_render_without_traits(glossary):
    g = glossary("v48121")
    block = render_selection(g.match("輝夜ちゃん"), show_traits=False)
    assert "Personality" not in block and "Tamatsukuri Kaguya" in block


def test_custom_terms():
    terms = parse_terms_file("# comment\n\n夜鷹 = Yotaka  # the train\n魔術師=Magus\n")
    assert [(t.ja, t.en, t.note) for t in terms] == [
        ("夜鷹", "Yotaka", "the train"),
        ("魔術師", "Magus", ""),
    ]
    g = Glossary([], terms, memory=0)
    sel = g.match("夜鷹に乗る")
    assert [t.en for t in sel.custom] == ["Yotaka"]
    assert "夜鷹 = Yotaka (the train)" in render_selection(sel)


def test_custom_terms_bad_line():
    with pytest.raises(ValueError, match="line 1"):
        parse_terms_file("no equals sign")
