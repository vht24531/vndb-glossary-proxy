from conftest import chat_body

from vndb_glossary_proxy import instruct
from vndb_glossary_proxy.glossary import Glossary


def g48121(chars):
    return Glossary(chars("v48121"), memory=0, always_include_protagonist=False)


def test_term_pairs_add_name_plus_honorific_and_kinship(chars):
    g = g48121(chars)
    line = "灯ちゃん、お兄ちゃんはどこ？"
    pairs = dict(instruct.term_pairs(g, g.match(line), line))
    assert pairs["灯ちゃん"] == "Akari-chan"
    assert pairs["灯"] == "Akari"
    assert pairs["お兄ちゃん"] == "Onii-chan"
    # longest first, so the model sees 灯ちゃん before 灯
    keys = list(pairs)
    assert keys.index("灯ちゃん") < keys.index("灯")


def test_term_pairs_skip_word_uses(chars):
    g = g48121(chars)
    for line in ("灯を消して。", "まるでお姫様みたいだ。"):
        pairs = dict(instruct.term_pairs(g, g.match(line), line))
        assert "灯" not in pairs and "姫" not in pairs and "姫様" not in pairs


def test_hymt_prompt_follows_model_card(chars):
    g = g48121(chars)
    line = "そう言って、敬礼した。"
    hist = [("笑留が部屋に入ってきた。", "Emiru entered the room.")]
    sel = g.match(hist[0][0] + "\n" + line)
    p = instruct.build_prompt("hymt", g, sel, line, hist)
    assert p.startswith("[Background Information]\n")
    assert "熊取笑留 (Kumatori Emiru): female, she/her" in p
    assert "笑留が部屋に入ってきた。 → Emiru entered the room." in p
    assert "Reference the following translations:\n" in p
    assert "笑留 translates to Emiru" in p
    assert p.endswith(
        "Translate the following text into English. Note that you must ONLY output "
        "the translated result without any additional explanation:\nそう言って、敬礼した。"
    )


def test_hymt_plain_line_is_card_default():
    p = instruct.build_prompt("hymt", None, None, "灯を消して。", [])
    assert p == (
        "Translate the following text into English. Note that you must ONLY output "
        "the translated result without any additional explanation:\n灯を消して。"
    )


def test_index_prompt_is_insttrans(chars):
    g = g48121(chars)
    line = "灯ちゃん、こっちにおいで。"
    p = instruct.build_prompt("index", g, g.match(line), line, [])
    assert p.startswith(
        "请将以下日语视觉小说台词翻译成英语，并且严格遵循所有约束要求。\n\n【源文】\n灯ちゃん"
    )
    assert "1. 【硬性要求】专名/术语对照: 灯ちゃん→Akari-chan、" in p
    assert "【注意】人物性别：布忍灯 (Nunose Akari): 女性，用 she/her" in p
    assert "onii-chan" in p  # style note
    assert p.endswith("只输出译文，不要有任何额外说明。")


def test_target_language_names():
    assert "into German." in instruct.build_prompt("hymt", None, None, "x", [], "de")
    assert "翻译成德语" in instruct.build_prompt("index", None, None, "x", [], "de")


async def test_hymt_format_through_proxy(make_client, upstream):
    client = await make_client("v48121", format="hymt", memory=0)
    body = chat_body(
        "そう言って、敬礼した。", history=[("笑留が部屋に入ってきた。", "Emiru entered the room.")]
    )
    r = await client.post("/v1/chat/completions", json=body)
    assert r.status == 200
    sent = upstream.seen[-1]["body"]
    assert [m["role"] for m in sent["messages"]] == ["user"]
    prompt = sent["messages"][0]["content"]
    assert "You are a translator" not in prompt
    assert "Kumatori Emiru): female" in prompt
    # the protagonist is not listed unless named: small models copy his "he"
    assert "Kaidou Seiji" not in prompt
    assert "chat_template_kwargs" not in sent


async def test_index_format_through_proxy(make_client, upstream):
    client = await make_client("v48121", format="index", memory=0)
    r = await client.post("/v1/chat/completions", json=chat_body("精治、行くぞ"))
    assert r.status == 200
    sent = upstream.seen[-1]["body"]
    prompt = sent["messages"][0]["content"]
    assert "精治→Seiji" in prompt
    assert "海堂精治 (Kaidou Seiji): 男性，用 he/him" in prompt
    assert sent["chat_template_kwargs"] == {"enable_thinking": False, "reasoning_effort": "none"}


async def test_instruct_preview(make_client):
    client = await make_client("v48121", format="hymt")
    r = await client.get("/preview", params={"text": "灯ちゃん"})
    assert "灯ちゃん translates to Akari-chan" in await r.text()


def test_honorifics_english_glossary(chars):
    g = g48121(chars)
    line = "灯ちゃん、お兄ちゃんはどこ？"
    pairs = dict(instruct.term_pairs(g, g.match(line), line, honorifics="english"))
    assert pairs["灯ちゃん"] == "Akari"
    assert pairs["お兄ちゃん"] == "big brother"
    p = instruct.build_prompt("index", g, g.match(line), line, [], honorifics="english")
    assert "不要保留日语敬称" in p and "不要译成 Mr./Ms." not in p
