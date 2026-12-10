"""Proxy tests against a fake OpenAI-compatible upstream."""

import json
import shutil

import pytest
from conftest import chat_body

from vndb_glossary_proxy.proxy import STATE, Settings, State, build_app


async def test_injects_only_mentioned_characters(make_client, upstream):
    client = await make_client(memory=0)
    r = await client.post("/v1/chat/completions", json=chat_body("さつき「おはよう」"))
    assert r.status == 200
    # the proxy writes the speaker label itself (--speaker given)
    assert (await r.json())["choices"][0]["message"]["content"] == 'Satsuki: "Good morning"'
    sent = upstream.seen[-1]["body"]["messages"]
    assert [m["role"] for m in sent] == ["system", "user"]
    system = sent[0]["content"]
    assert "Asakura Satsuki" in system
    assert "Fukamachi Satoru" in system  # protagonist always included
    assert "Miyahara Suzu" not in system
    assert "You are a translator." not in system  # replace mode
    assert sent[1]["content"] == "「おはよう」"  # name taken off; the model sees who speaks
    assert "Spoken by さつき (Asakura Satsuki)" in system


async def test_plamo_format(make_client, upstream):
    client = await make_client(format="plamo", memory=0)
    body = chat_body("「さつき、おはよう」", history=[("鈴ちゃん", "Suzu-chan")])
    body["stop"] = "\n\n"
    r = await client.post("/v1/chat/completions", json=body)
    assert r.status == 200
    sent = upstream.seen[-1]["body"]
    assert len(sent["messages"]) == 1 and sent["messages"][0]["role"] == "user"
    prompt = sent["messages"][0]["content"]
    assert prompt.startswith("<|plamo:tag|>dataset<|plamo:msg|>translation")
    assert "You are a translator" not in prompt  # client system prompt dropped
    assert "<|plamo:index|>さつき<|plamo:item|>Satsuki" in prompt
    assert "<|plamo:index|>鈴<|plamo:item|>" not in prompt  # 鈴 not a name in this line
    assert "<|plamo:msg|>鈴ちゃん<|plamo:tag|>output" in prompt  # history kept
    assert prompt.endswith("<|plamo:val|>en<|plamo:msg|>")
    assert sent["stop"] == ["\n\n", "<|plamo:tag|>", "<|plamo:bos|>"]


async def test_fix_pronouns_json(make_client, upstream):
    client = await make_client("v48121", format="plamo", fix_pronouns=True)
    upstream.state["reply"] = "Saying that, he saluted."
    body = chat_body(
        "そう言って、敬礼した。", history=[("笑留が部屋に入ってきた。", "Emiru entered.")]
    )
    r = await client.post("/v1/chat/completions", json=body)
    assert (await r.json())["choices"][0]["message"]["content"] == "Saying that, she saluted."


async def test_fix_pronouns_stream(make_client, upstream):
    client = await make_client("v48121", format="plamo", fix_pronouns=True)
    upstream.state["reply"] = "Saying that, he saluted."
    body = chat_body(
        "そう言って、敬礼した。",
        history=[("笑留が部屋に入ってきた。", "Emiru entered.")],
        stream=True,
    )
    r = await client.post("/v1/chat/completions", json=body)
    text = await r.text()
    joined = "".join(
        json.loads(ln[6:])["choices"][0]["delta"].get("content", "")
        for ln in text.splitlines()
        if ln.startswith("data: {")
    )
    assert joined == "Saying that, she saluted."
    assert text.rstrip().endswith("data: [DONE]")


async def test_fix_pronouns_off_by_default(make_client, upstream):
    client = await make_client("v48121", format="plamo")
    upstream.state["reply"] = "Saying that, he saluted."
    body = chat_body(
        "そう言って、敬礼した。", history=[("笑留が部屋に入ってきた。", "Emiru entered.")]
    )
    r = await client.post("/v1/chat/completions", json=body)
    assert (await r.json())["choices"][0]["message"]["content"] == "Saying that, he saluted."


async def test_plamo_preview(make_client):
    client = await make_client(format="plamo")
    r = await client.get("/preview", params={"text": "朝倉さん"})
    assert "<|plamo:index|>朝倉<|plamo:item|>Asakura" in await r.text()


async def test_append_mode_keeps_client_prompt(make_client, upstream):
    client = await make_client(mode="append")
    await client.post("/v1/chat/completions", json=chat_body("さつき"))
    system = upstream.seen[-1]["body"]["messages"][0]["content"]
    assert system.startswith("You are a translator.")
    assert "Asakura Satsuki" in system


async def test_context_lines_count(make_client, upstream):
    client = await make_client(memory=0)
    body = chat_body("「うん」", history=[("鈴ちゃん、おはよう", "Morning, Suzu-chan")])
    await client.post("/v1/chat/completions", json=body)
    sent = upstream.seen[-1]["body"]["messages"]
    assert "Miyahara Suzu" in sent[0]["content"]
    assert len(sent) == 4  # history preserved


async def test_streaming_passthrough(make_client):
    client = await make_client()
    r = await client.post("/v1/chat/completions", json=chat_body("さつき", stream=True))
    assert r.headers["Content-Type"].startswith("text/event-stream")
    text = await r.text()
    assert text.count("data: ") == 3 and text.endswith("data: [DONE]\n\n")


async def test_api_key_and_model_override(make_client, upstream):
    client = await make_client(api_key="sk-test", model="forced")
    await client.post(
        "/v1/chat/completions", json=chat_body("x"), headers={"Authorization": "Bearer client-key"}
    )
    seen = upstream.seen[-1]
    assert seen["headers"]["Authorization"] == "Bearer sk-test"
    assert seen["body"]["model"] == "forced"


async def test_client_auth_forwarded_without_key(make_client, upstream):
    client = await make_client()
    await client.post(
        "/v1/chat/completions", json=chat_body("x"), headers={"Authorization": "Bearer client-key"}
    )
    assert upstream.seen[-1]["headers"]["Authorization"] == "Bearer client-key"


async def test_models_passthrough(make_client):
    client = await make_client()
    r = await client.get("/v1/models")
    assert (await r.json())["data"][0]["id"] == "test-model"


async def test_no_vn_uses_base_prompt_only(make_client, upstream):
    client = await make_client(vid=None)
    await client.post("/v1/chat/completions", json=chat_body("さつき"))
    system = upstream.seen[-1]["body"]["messages"][0]["content"]
    assert "Characters in this scene" not in system
    assert "visual novels" in system


async def test_switch_vn_at_runtime(make_client):
    client = await make_client()
    r = await client.post("/vn", json={"vndb_id": "48121"})
    assert r.status == 200
    assert (await r.json())["vn"] == "v48121"
    r = await client.get("/preview", params={"text": "姫ちゃん"})
    assert "Hoshida Hime" in await r.text()


async def test_switch_vn_bad_id(make_client):
    client = await make_client()
    r = await client.post("/vn", json={"vndb_id": "nope"})
    assert r.status == 400


async def test_invalid_json(make_client):
    client = await make_client()
    r = await client.post("/v1/chat/completions", data=b"{not json")
    assert r.status == 400


async def test_upstream_down(aiohttp_client, store):
    st = State(Settings(upstream="http://127.0.0.1:9/v1"), store)
    client = await aiohttp_client(build_app(st))
    r = await client.post("/v1/chat/completions", json=chat_body("x"))
    assert r.status == 502


def test_store_list(store, tmp_path):
    rows = store.list()
    assert [r["vndb_id"] for r in rows] == ["v11928", "v48121"]
    (tmp_path / "v11928.terms.txt").write_text("夜鷹 = Yotaka\n", encoding="utf-8")
    assert store.list()[0]["terms"] is True
    assert store.load_terms("v11928")[0].en == "Yotaka"
    shutil.rmtree(tmp_path)
    assert store.list() == []


async def test_reasoning_off_for_local_backend(make_client, upstream):
    client = await make_client(memory=0)  # upstream is 127.0.0.1 -> auto = off
    await client.post("/v1/chat/completions", json=chat_body("さつき「おはよう」"))
    sent = upstream.seen[-1]["body"]
    assert sent["reasoning_effort"] == "none"
    assert sent["chat_template_kwargs"] == {"enable_thinking": False, "reasoning_effort": "none"}


async def test_reasoning_keep_and_client_values_win(make_client, upstream):
    client = await make_client(memory=0, reasoning="keep")
    await client.post("/v1/chat/completions", json=chat_body("おはよう"))
    assert "reasoning_effort" not in upstream.seen[-1]["body"]
    client = await make_client(memory=0, reasoning="off")
    body = chat_body("おはよう")
    body["reasoning_effort"] = "low"
    await client.post("/v1/chat/completions", json=body)
    assert upstream.seen[-1]["body"]["reasoning_effort"] == "low"


def test_is_local():
    from vndb_glossary_proxy.proxy import is_local

    for url in (
        "http://127.0.0.1:1234/v1",
        "http://localhost:1234/v1",
        "http://192.168.8.153:8317/v1",
    ):
        assert is_local(url)
    for url in ("https://api.deepseek.com/v1", "https://openrouter.ai/api/v1"):
        assert not is_local(url)


async def test_plamo_glossary_has_kinship_terms(make_client, upstream):
    client = await make_client("v48121", format="plamo", memory=0)
    await client.post("/v1/chat/completions", json=chat_body("「お兄ちゃん、灯ちゃんは？」"))
    prompt = upstream.seen[-1]["body"]["messages"][0]["content"]
    assert "<|plamo:index|>お兄ちゃん<|plamo:item|>Onii-chan" in prompt
    assert "<|plamo:index|>灯ちゃん<|plamo:item|>Akari-chan" in prompt


async def test_honorifics_english_openai(make_client, upstream):
    client = await make_client("v48121", memory=0, honorifics="english")
    await client.post("/v1/chat/completions", json=chat_body("「お兄ちゃん、灯ちゃんは？」"))
    system = upstream.seen[-1]["body"]["messages"][0]["content"]
    assert "Use natural English instead of Japanese address terms" in system
    assert "- お兄ちゃん = big brother" in system
    assert "- 灯ちゃん = Akari" in system
    status = await (await client.get("/status")).json()
    assert status["honorifics"] == "english"


async def test_prompt_keeps_speaker_names(make_client, upstream):
    client = await make_client("v48121", memory=0)
    await client.post("/v1/chat/completions", json=chat_body("輝夜「うるさい」"))
    system = upstream.seen[-1]["body"]["messages"][0]["content"]
    assert 'keep it as Name: "…"' in system
    assert "no speaker labels" not in system


@pytest.mark.parametrize(
    ("line", "speaker"),
    [
        ("輝夜「うるさい」", "輝夜"),
        ("笑留「隊長、異常ありません！」", "笑留"),
        ("  伊織『行くぞ』", "伊織"),
        ("熊取さん、護衛お願いね。", None),
        ("「お兄ちゃん」", None),
        ("そう言って「はい」と答えた。", None),
        ("灯を消して。", None),
    ],
)
def test_speaker_note(line, speaker):
    from vndb_glossary_proxy.proxy import speaker_note

    note = speaker_note(line)
    if speaker:
        assert f"speaker name {speaker}:" in note
    elif "「" in line or "『" in line:
        assert "no speaker name. Do not add one." in note
    else:
        assert "no speaker name and no 「」: reply without quotation marks." in note


async def test_client_vndb_id_switches_vn(make_client, upstream):
    """LunaTranslator sends the attached game's VNDB id; the proxy follows it."""
    client = await make_client("v48121", memory=0)
    body = {**chat_body("さつき「おはよう」"), "vndb_id": 11928}
    r = await client.post("/v1/chat/completions", json=body)
    assert r.status == 200
    sent = upstream.seen[-1]["body"]
    assert "vndb_id" not in sent  # never forwarded upstream
    assert "Asakura Satsuki" in sent["messages"][0]["content"]
    status = await (await client.get("/status")).json()
    assert status["vn"] == "v11928"


@pytest.mark.parametrize("vid", [0, "", None, "0"])
async def test_client_vndb_id_zero_keeps_vn(make_client, upstream, vid):
    """0 = Luna has no id for this game (or no game attached): keep the current VN."""
    client = await make_client("v11928", memory=0)
    body = {**chat_body("さつき「おはよう」"), "vndb_id": vid}
    await client.post("/v1/chat/completions", json=body)
    assert "vndb_id" not in upstream.seen[-1]["body"]
    status = await (await client.get("/status")).json()
    assert status["vn"] == "v11928"


async def test_client_vndb_id_unknown_keeps_vn(make_client, upstream, monkeypatch):
    """A VN that can't be loaded (offline, bad id) keeps the old one and isn't retried at once."""
    from vndb_glossary_proxy import vndb

    client = await make_client("v11928", memory=0)
    calls = []

    def boom(self, vid, refresh=False):
        calls.append(vid)
        raise vndb.VndbError("offline")

    monkeypatch.setattr(type(client.server.app[STATE].store), "fetch", boom)
    for _ in range(3):
        body = {**chat_body("さつき「おはよう」"), "vndb_id": "v99999"}
        r = await client.post("/v1/chat/completions", json=body)
        assert r.status == 200
    assert calls == ["v99999"]
    status = await (await client.get("/status")).json()
    assert status["vn"] == "v11928"
