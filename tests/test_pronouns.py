import pytest

from vndb_glossary_proxy.glossary import Glossary
from vndb_glossary_proxy.pronouns import apply_fix, plan_fix


@pytest.fixture
def g(chars):
    return Glossary(chars("v48121"), memory=0, always_include_protagonist=False)


@pytest.mark.parametrize(
    "history,current,expected",
    [
        (["笑留が部屋に入ってきた。"], "そう言って、敬礼した。", "f"),
        (["伊織は窓の外を見ていた。"], "「行くぞ」と言って、立ち上がった。", "f"),
        (["精治が部屋に入ってきた。"], "そう言って、微笑んだ。", "m"),
        (["由香利先生が来た。"], "振り返って、手を振った。", "f"),  # 先生 is her honorific
        ([], "灯ちゃんは笑った。", "f"),
    ],
)
def test_plan_fix_single_gender(g, history, current, expected):
    assert plan_fix(g, current, history)[0] == expected


@pytest.mark.parametrize(
    "history,current,reason",
    [
        (["笑留と精治が話している。"], "そう言って、笑った。", "no single-gender subject"),
        (["笑留が父に話しかけた。"], "彼は黙って頷いた。", "explicit pronoun"),
        (["笑留が父に話しかけた。"], "黙って頷いた。", "other people mentioned"),
        (["笑留が店員に声をかけた。"], "笑顔で頷いた。", "other people mentioned"),
        (["雨が降っていた。"], "そう言って、笑った。", "no single-gender subject"),
    ],
)
def test_plan_fix_refuses_when_unsure(g, history, current, reason):
    assert plan_fix(g, current, history) == (None, reason)


def test_plan_fix_window(g):
    hist = ["笑留が部屋に入ってきた。", "「隊長、報告です」"]
    assert plan_fix(g, "そう言って、敬礼した。", hist, window=2)[0] == "f"
    assert plan_fix(g, "そう言って、敬礼した。", hist, window=1)[0] is None


@pytest.mark.parametrize(
    "text,gender,expected",
    [
        ("Saying that, he saluted.", "f", "Saying that, she saluted."),
        ("He looked at his hands and hid them.", "f", "She looked at her hands and hid them."),
        ("He hurt himself.", "f", "She hurt herself."),
        ("She smiled. Then she left.", "m", "He smiled. Then he left."),
        ("I turned around and waved.", "f", "I turned around and waved."),
        ("The theme of the shepherd.", "f", "The theme of the shepherd."),  # whole words only
        ("He told her to wait.", "f", "He told her to wait."),  # both genders: leave it
        ("Saying that, he saluted.", None, "Saying that, he saluted."),
    ],
)
def test_apply_fix(text, gender, expected):
    assert apply_fix(text, gender) == expected
