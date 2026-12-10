"""Speaker names: detection, merging separate name hooks, labels."""

import pytest
from conftest import chat_body

from vndb_glossary_proxy import speaker

KAORI = "【深町 かおり】"


@pytest.mark.parametrize(
    ("text", "merged"),
    [
        # Luna joins separate name/text hooks with \n, in hook selection order
        (
            "「今日の朝食は、悟くんが好きな焼き魚にしたわ」\n【深町 かおり】",
            "深町かおり「今日の朝食は、悟くんが好きな焼き魚にしたわ」",
        ),
        (
            "【深町 かおり】\n「今日の朝食は焼き魚にしたわ」",
            "深町かおり「今日の朝食は焼き魚にしたわ」",
        ),
        ("今日の朝食は焼き魚にしたわ\n【かおり】", "かおり「今日の朝食は焼き魚にしたわ」"),
        ("「おはよう」\n深町かおり", "深町かおり「おはよう」"),  # bare known name
        # the game broke the sentence over two lines (Saiminjutsu 3)
        (
            "「うん。悟くんも大人っぽくなったなぁ、って\n思っていたの」\n【深町 かおり】",
            "深町かおり「うん。悟くんも大人っぽくなったなぁ、って思っていたの」",
        ),
        ("「おはよう」\nおはよう", None),  # bare word that is no name: untouched
        ("「おはよう」\n「元気？」", None),  # two dialogue lines, no name
        ("【かおり】\n【悟】", None),  # two names
        ("さつき「おはよう」", "さつき「おはよう」"),  # already one line
        ("そう言って「はい」と答えた。", None),  # narration with a quote
        ("本当？「うん」", None),  # a question, not a name
        ("【？？？】\n「誰かいるの？」", "？？？「誰かいるの？」"),  # unknown speaker
    ],
)
def test_merged(glossary, text, merged):
    assert speaker.merged(text, glossary("v11928")) == (merged or text)


@pytest.mark.parametrize(
    ("mode", "label"),
    [("given", "Kaori"), ("full", "Fukamachi Kaori"), ("source", "Fukamachi Kaori")],
)
def test_labels_full_name_source(glossary, mode, label):
    sp = speaker.parse("「おはよう」\n" + KAORI, glossary("v11928"), mode)
    assert sp.label == label and sp.dialogue == "「おはよう」"


def test_source_label_follows_the_game(glossary):
    g = glossary("v11928")
    assert speaker.parse("【かおり】\n「おはよう」", g, "source").label == "Kaori"
    assert speaker.parse("【深町 かおり】\n「おはよう」", g, "source").label == "Fukamachi Kaori"
    # family name shared by Satoru and Kaori: only the source form is safe
    assert speaker.parse("深町「おはよう」", g, "given").label == "Fukamachi"


def test_unknown_names_left_to_the_model(glossary):
    sp = speaker.parse("【店員】\n「いらっしゃいませ」", glossary("v11928"), "given")
    assert sp is not None and sp.label is None and sp.dialogue == "「いらっしゃいませ」"
    assert speaker.parse("【？？？】\n「誰？」", glossary("v11928")).label == "???"


@pytest.mark.parametrize(
    ("reply", "mode", "out"),
    [
        ('"Good morning."', "given", 'Kaori: "Good morning."'),
        ("Good morning.", "given", 'Kaori: "Good morning."'),  # quotes restored
        ('Kaori: "Good morning."', "given", 'Kaori: "Good morning."'),  # no double label
        ('Fukamachi Kaori: "Good morning."', "full", 'Fukamachi Kaori: "Good morning."'),
        ('Kaori Fukamachi: "Good morning."', "given", 'Kaori: "Good morning."'),
        ('Kaori: "Good morning."', "none", '"Good morning."'),
        ('"Note: this is fine."', "given", 'Kaori: "Note: this is fine."'),
    ],
)
def test_finish(glossary, reply, mode, out):
    sp = speaker.parse("「おはよう」\n" + KAORI, glossary("v11928"), mode)
    assert speaker.finish(reply, sp, mode) == out


async def test_split_hooks_plamo(make_client, upstream):
    client = await make_client("v11928", format="plamo", memory=0)
    upstream.state["reply"] = '"Yes. I just thought you had grown up, Satoru-kun."'
    line = "「うん。悟くんも大人っぽくなったなぁ、って\n思っていたの」\n【深町 かおり】"
    r = await client.post("/v1/chat/completions", json=chat_body(line))
    prompt = upstream.seen[-1]["body"]["messages"][0]["content"]
    # only the dialogue is sent; the proxy writes the label
    assert (
        "<|plamo:msg|>「うん。悟くんも大人っぽくなったなぁ、って思っていたの」<|plamo:tag|>"
        in prompt
    )
    reply = (await r.json())["choices"][0]["message"]["content"]
    assert reply == 'Kaori: "Yes. I just thought you had grown up, Satoru-kun."'


@pytest.mark.parametrize(
    ("mode", "out"),
    [
        ("given", 'Kaori: "Good morning"'),
        ("full", 'Fukamachi Kaori: "Good morning"'),
        ("source", 'Fukamachi Kaori: "Good morning"'),
        ("none", '"Good morning"'),
    ],
)
async def test_speaker_modes_openai(make_client, upstream, mode, out):
    client = await make_client("v11928", memory=0, speaker=mode)
    upstream.state["reply"] = 'Fukamachi Kaori: "Good morning"'  # model adds a name anyway
    r = await client.post("/v1/chat/completions", json=chat_body("「おはよう」\n【深町 かおり】"))
    assert (await r.json())["choices"][0]["message"]["content"] == out
    sent = upstream.seen[-1]["body"]["messages"]
    assert sent[-1]["content"] == "「おはよう」"


async def test_speaker_label_streamed(make_client, upstream):
    client = await make_client("v11928", memory=0)
    upstream.state["reply"] = '"Good morning, Satoru-kun."'
    r = await client.post(
        "/v1/chat/completions", json=chat_body("深町かおり「おはよう、悟くん」", stream=True)
    )
    text = await r.text()
    assert "Kaori: " in text and text.count("Kaori") == 1


async def test_no_speaker_untouched(make_client, upstream):
    client = await make_client("v11928", memory=0)
    upstream.state["reply"] = "Turn off the light."
    r = await client.post("/v1/chat/completions", json=chat_body("灯を消して。"))
    assert (await r.json())["choices"][0]["message"]["content"] == "Turn off the light."
