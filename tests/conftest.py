import json
from pathlib import Path

import pytest
from aiohttp import web

from vndb_glossary_proxy import vndb
from vndb_glossary_proxy.glossary import Glossary
from vndb_glossary_proxy.proxy import Settings, State, build_app
from vndb_glossary_proxy.store import Store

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


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    for vid in ("v11928", "v48121"):
        data = json.loads((FIXTURES / f"{vid}_characters.json").read_text(encoding="utf-8"))
        s.save(vid, f"title {vid}", data["results"])
    return s


@pytest.fixture
async def upstream(aiohttp_server):
    """Records requests; streams SSE when asked to."""
    seen: list[dict] = []
    state = {"reply": "Good morning"}

    async def chat(request):
        body = await request.json()
        seen.append({"body": body, "headers": dict(request.headers), "path": request.path})
        if body.get("stream"):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            words = state["reply"].split(" ")
            for i, word in enumerate(words):
                word = word + (" " if i < len(words) - 1 else "")
                chunk = {"choices": [{"delta": {"content": word}}]}
                await resp.write(f"data: {json.dumps(chunk)}\n\n".encode())
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
            return resp
        return web.json_response(
            {"choices": [{"message": {"role": "assistant", "content": state["reply"]}}]}
        )

    async def models(request):
        seen.append({"path": request.path, "headers": dict(request.headers)})
        return web.json_response({"data": [{"id": "test-model"}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_get("/v1/models", models)
    server = await aiohttp_server(app)
    server.seen = seen

    server.state = state
    return server


@pytest.fixture
def make_client(aiohttp_client, upstream, store):
    async def make(vid="v11928", **settings):
        st = State(Settings(upstream=str(upstream.make_url("/v1")), **settings), store)
        st.load_vn(vid)
        client = await aiohttp_client(build_app(st))
        client.state = st
        return client

    return make


def chat_body(text, system="You are a translator.", stream=False, history=()):
    msgs = [{"role": "system", "content": system}]
    for u, a in history:
        msgs += [{"role": "user", "content": u}, {"role": "assistant", "content": a}]
    msgs.append({"role": "user", "content": text})
    return {"model": "client-model", "messages": msgs, "stream": stream}
