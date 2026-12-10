"""OpenAI-compatible proxy that adds a per-request VN glossary."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from . import instruct, plamo, pronouns, speaker, vndb
from .glossary import Glossary, address_pairs, render_selection, with_address_pairs
from .prompt import base_prompt, build_system_prompt
from .store import Store

log = logging.getLogger("vgp")

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
    "host",
}

CONTEXT_USER_MESSAGES = 4  # how many recent user turns to scan for names


@dataclass
class Post:
    """What to do with the model's reply before it goes back to the client."""

    gender: str | None = None  # pronoun fix 'm'/'f'
    speaker: speaker.Speaker | None = None  # put this speaker's label in front
    mode: str = "given"

    def __bool__(self) -> bool:
        return bool(self.gender or self.speaker)

    def apply(self, text: str) -> str:
        text = pronouns.apply_fix(text, self.gender) if self.gender else text
        return speaker.finish(text, self.speaker, self.mode) if self.speaker else text


@dataclass
class Settings:
    upstream: str = "http://127.0.0.1:1234/v1"
    api_key: str | None = None
    model: str | None = None
    mode: str = "replace"  # replace | append
    format: str = "openai"  # openai | plamo | hymt | index
    target_lang: str = "en"
    fix_pronouns: bool = False  # rewrite he/she in replies (see pronouns.py)
    honorifics: str = "keep"  # keep: -chan, onii-chan in romaji | english: natural English
    speaker: str = "given"  # given | source | full | none: how the proxy writes speaker names
    reasoning: str = "auto"  # off | keep | auto (off for local backends, keep for cloud APIs)
    spoilers: int = 0
    memory: int = 5
    traits: bool = True
    base_prompt: str | None = None  # None: built-in prompt for the honorifics setting
    debug: bool = False


@dataclass
class State:
    settings: Settings
    store: Store
    vid: str | None = None
    title: str = ""
    glossary: Glossary | None = None
    stats: dict = field(default_factory=lambda: {"requests": 0, "injected": 0})
    vn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    vn_failed: dict = field(default_factory=dict)  # vid -> monotonic time of a failed load

    def load_vn(self, vid: str | None, refresh: bool = False) -> None:
        if not vid:
            self.vid, self.title, self.glossary = None, "", None
            return
        vid = vndb.normalize_vid(vid)
        rec = self.store.get(vid, refresh=refresh)
        chars = vndb.parse_characters(rec["characters"], vid, self.settings.spoilers)
        self.glossary = Glossary(chars, self.store.load_terms(vid), memory=self.settings.memory)
        self.vid, self.title = vid, rec.get("title", "")
        log.info(
            "Active VN: %s %s (%d characters, %d custom terms)",
            vid,
            self.title,
            len(chars),
            len(self.glossary.custom),
        )


# ---------------------------------------------------------------- helpers


def message_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def _select(state: State, user_turns: list[str]):
    """Characters for the newest line + memory + names in the client's context lines."""
    newest = user_turns[-1] if user_turns else ""
    sel = state.glossary.select(newest)
    earlier = state.glossary.match("\n".join(user_turns[-CONTEXT_USER_MESSAGES:-1]))
    ids = {c.id for c in sel.characters} | {c.id for c in earlier.characters}
    sel.characters = [c for c in state.glossary.characters if c.id in ids]
    return sel


def rewrite_body_plamo(body: dict, state: State) -> tuple[dict, list[str], Post]:
    """Turn a chat request into a single PFML3 prompt for PLaMo 3 Translate."""
    s = state.settings
    history, current = plamo.split_turns(body["messages"], message_text)
    post = Post(mode=s.speaker, speaker=find_speaker(state, current))
    send = post.speaker.dialogue if post.speaker else current
    pairs: list[tuple[str, str]] = []
    context = ""
    names: list[str] = []
    if state.glossary is not None and current and s.fix_pronouns:
        post.gender, why = pronouns.plan_fix(state.glossary, current, [src for src, _ in history])
        log.debug("pronoun fix: %s (%s)", post.gender, why)
    if state.glossary is not None and current:
        turns = [src for src, _ in history] + [current]
        sel = _select(state, turns)
        pairs = plamo.glossary_pairs(state.glossary, sel, send)
        if s.traits:
            context = plamo.context_text(sel)
        names = [c.name for c in sel.characters] + [t.ja for t in sel.custom]
    pairs = with_address_pairs(pairs, send, s.honorifics)
    prompt = plamo.build_prompt(history, send, pairs, context, target_lang=s.target_lang)
    body = dict(body)
    body["messages"] = [{"role": "user", "content": prompt}]
    stop = body.get("stop")
    stop = [stop] if isinstance(stop, str) else list(stop or [])
    body["stop"] = stop + [t for t in plamo.STOP if t not in stop]
    if s.model:
        body["model"] = s.model
    return body, names, post


def rewrite_body_instruct(body: dict, state: State) -> tuple[dict, list[str], Post]:
    """One user message in Hy-MT3's / Index-Translate's trained template."""
    s = state.settings
    history, current = plamo.split_turns(body["messages"], message_text)
    post = Post(mode=s.speaker, speaker=find_speaker(state, current))
    send = post.speaker.dialogue if post.speaker else current
    sel = None
    names: list[str] = []
    if state.glossary is not None and current:
        turns = [src for src, _ in history] + [current]
        sel = _select(state, turns)
        # Only people named in these lines: the always-included protagonist
        # makes small translation models pick his pronoun for everyone.
        named_text = "\n".join(turns[-CONTEXT_USER_MESSAGES:])
        named = {c.id for c in state.glossary.match(named_text).characters}
        if post.speaker and post.speaker.character:
            named.add(post.speaker.character.id)
        sel.characters = [c for c in sel.characters if c.id in named]
        names = [c.name for c in sel.characters] + [t.ja for t in sel.custom]
        if s.fix_pronouns:
            post.gender, _ = pronouns.plan_fix(state.glossary, current, [src for src, _ in history])
    prompt = instruct.build_prompt(
        s.format, state.glossary, sel, send, history, s.target_lang, s.traits, s.honorifics
    )
    body = dict(body)
    body["messages"] = [{"role": "user", "content": prompt}]
    if s.format == "index":
        # The model card disables thinking; LM Studio ignores unknown fields.
        body = disable_thinking(body)
    if s.model:
        body["model"] = s.model
    return body, names, post


def rewrite_body(body: dict, state: State) -> tuple[dict, list[str], Post]:
    """Return (request body with our prompt, matched names, what to do with the reply)."""
    s = state.settings
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body, [], Post()
    body = merge_name_lines(body, state.glossary)
    messages = body["messages"]
    if s.format == "plamo":
        return rewrite_body_plamo(body, state)
    if s.format in instruct.FORMATS:
        return rewrite_body_instruct(body, state)
    client_system = "\n\n".join(message_text(m) for m in messages if m.get("role") == "system")
    rest = [m for m in messages if m.get("role") != "system"]

    names: list[str] = []
    block = ""
    if state.glossary is not None:
        user_turns = [message_text(m) for m in rest if m.get("role") == "user"]
        sel = _select(state, user_turns)
        block = render_selection(sel, s.traits)
        names = [c.name for c in sel.characters] + [t.ja for t in sel.custom]
    last = max((i for i, m in enumerate(rest) if m.get("role") == "user"), default=None)
    newest = message_text(rest[last]) if last is not None else ""
    post = Post(mode=s.speaker, speaker=find_speaker(state, newest))
    send = post.speaker.dialogue if post.speaker else newest
    block = "\n\n".join(
        p for p in (block, address_block(state, send), speaker_note(newest, post.speaker)) if p
    )

    if state.glossary is not None and s.fix_pronouns:
        turns = [message_text(m) for m in rest if m.get("role") == "user"]
        if turns:
            post.gender, _ = pronouns.plan_fix(state.glossary, turns[-1], turns[:-1])

    if post.speaker and last is not None:
        rest = list(rest)
        rest[last] = {**rest[last], "content": send}
    system = build_system_prompt(system_base(s), block, client_system or None, s.mode)
    body = dict(body)
    body["messages"] = [{"role": "system", "content": system}] + rest
    if thinking_off(s):
        body = disable_thinking(body)
    if s.model:
        body["model"] = s.model
    return body, names, post


def merge_name_lines(body: dict, glossary: Glossary | None) -> dict:
    """Every user message (history too) as one Name「…」 line when it has a speaker."""
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return body
    out = []
    for m in msgs:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            one = speaker.merged(m["content"], glossary)
            if one != m["content"]:
                m = {**m, "content": one}
        out.append(m)
    return {**body, "messages": out}


def find_speaker(state: State, newest: str) -> speaker.Speaker | None:
    """Speaker of the newest line, when the proxy will write the label itself."""
    mode = state.settings.speaker
    sp = speaker.parse(newest, state.glossary, mode)
    if sp is None or not (sp.known or mode == "none"):
        return None  # no speaker, or a name we can't render (店員): the model writes it
    return sp


def speaker_note(line: str, sp: speaker.Speaker | None = None) -> str:
    """Tell the model per line who speaks, so it neither invents nor drops names.

    With only a general rule, Gemma 4 prefixed a line with no speaker
    (熊取さん、護衛お願いね。) with the protagonist's name from the character list.
    """
    if sp is not None:
        who = sp.name_ja + (f" ({sp.character.name})" if sp.character else "")
        return (
            f"# This line\nSpoken by {who}. Translate only the dialogue in quotes; "
            "do not write the speaker's name."
        )
    found = speaker.split(line)
    if found:
        return f'# This line\nIt starts with the speaker name {found[0]}: write it as Name: "…".'
    if "「" not in line and "『" not in line:
        return "# This line\nIt has no speaker name and no 「」: reply without quotation marks."
    return "# This line\nIt has no speaker name. Do not add one."


def system_base(s: Settings) -> str:
    return s.base_prompt if s.base_prompt is not None else base_prompt(s.honorifics)


def address_block(state: State, line: str) -> str:
    """Name+honorific and kinship forms in the newest line, as explicit terms.

    A general style rule alone isn't enough: in tests chat models kept
    "Onii-chan" under --honorifics english until the line's terms were listed.
    """
    names: list[tuple[str, str]] = []
    if state.glossary is not None:
        names = plamo.glossary_pairs(state.glossary, state.glossary.match(line), line)
    pairs = address_pairs(dict(names), line, state.settings.honorifics)
    if not pairs:
        return ""
    return "# Address terms in this line\nTranslate them like this.\n" + "\n".join(
        f"- {ja} = {en}" for ja, en in sorted(pairs.items(), key=lambda kv: -len(kv[0]))
    )


def is_local(url: str) -> bool:
    """True for backends on this machine or the home network (LM Studio, llama.cpp...)."""
    host = (urlsplit(url).hostname or "").lower()
    if host in ("localhost", "") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def thinking_off(s: Settings) -> bool:
    """auto: local servers accept the extra fields; cloud APIs may reject them."""
    if s.reasoning == "auto":
        return is_local(s.upstream)
    return s.reasoning == "off"


def disable_thinking(body: dict) -> dict:
    """Ask the backend not to think before translating.

    Thinking models (Gemma 4, Qwen, Inkling...) otherwise spend hundreds of
    tokens per line, which is slow and can use up max_tokens before any
    translation appears. reasoning_effort "none" is what LM Studio reads on
    /v1/chat/completions; chat_template_kwargs is what llama.cpp and vLLM pass
    to the model's chat template. Some templates (Inkling 2) read only
    reasoning_effort, and llama.cpp drops a top-level "none" before the
    template sees it (llama.cpp #32753), so it goes in the kwargs as well.
    Values the client set itself are kept.
    """
    body = dict(body)
    body.setdefault("reasoning_effort", "none")
    kwargs = dict(body.get("chat_template_kwargs") or {})
    kwargs.setdefault("enable_thinking", False)
    kwargs.setdefault("reasoning_effort", "none")
    body["chat_template_kwargs"] = kwargs
    return body


def upstream_headers(request: web.Request, settings: Settings) -> dict:
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    return headers


def response_headers(up: aiohttp.ClientResponse) -> dict:
    return {k: v for k, v in up.headers.items() if k.lower() not in HOP_BY_HOP}


# ---------------------------------------------------------------- handlers

STATE = web.AppKey("state", State)
SESSION = web.AppKey("session", aiohttp.ClientSession)


async def _forward(
    request: web.Request, path: str, data: bytes | None, post: Post | None = None
) -> web.StreamResponse:
    state, session = request.app[STATE], request.app[SESSION]
    url = state.settings.upstream.rstrip("/") + path
    if request.query_string:
        url += "?" + request.query_string
    try:
        up = await session.request(
            request.method, url, data=data, headers=upstream_headers(request, state.settings)
        )
    except aiohttp.ClientError as e:
        log.warning("upstream unreachable: %s", e)
        return web.json_response(
            {"error": {"message": f"upstream unreachable: {e}", "type": "proxy_error"}}, status=502
        )
    if post and up.status == 200:
        try:
            raw = await up.read()
        finally:
            up.release()
        fixed = fix_response(raw, post, up.headers.get("Content-Type", ""))
        return web.Response(status=200, body=fixed, headers=response_headers(up))
    resp = web.StreamResponse(status=up.status, headers=response_headers(up))
    try:
        await resp.prepare(request)
        async for chunk in up.content.iter_any():
            await resp.write(chunk)
        await resp.write_eof()
    except (aiohttp.ClientError, ConnectionError, asyncio.CancelledError) as e:
        # Client gave up (Ctrl+C, timeout, Luna skipping a line): nothing to send to.
        log.debug("stream ended early: %r", e)
        if isinstance(e, asyncio.CancelledError):
            raise
    finally:
        up.release()
    return resp


def fix_response(raw: bytes, post: Post | str, content_type: str) -> bytes:
    """Apply the pronoun fix / speaker label to a complete chat completion (JSON or SSE)."""
    if isinstance(post, str):
        post = Post(gender=post)
    text = raw.decode("utf-8", "replace")
    if "text/event-stream" in content_type or text.lstrip().startswith("data:"):
        events = []
        for block in re.split(r"\r?\n\r?\n", text):
            data = "\n".join(ln[5:].lstrip() for ln in block.splitlines() if ln.startswith("data:"))
            if data:
                events.append(data)
        parsed = []
        full = ""
        for ev in events:
            try:
                obj = json.loads(ev)
            except json.JSONDecodeError:
                parsed.append(ev)
                continue
            for ch in obj.get("choices") or []:
                full += (ch.get("delta") or {}).get("content") or ""
            parsed.append(obj)
        new = post.apply(full)
        if new == full:
            return raw
        out, placed = [], False
        for obj in parsed:
            if isinstance(obj, dict):
                for ch in obj.get("choices") or []:
                    delta = ch.get("delta") or {}
                    if delta.get("content"):
                        delta["content"] = "" if placed else new
                        placed = True
                obj = json.dumps(obj, ensure_ascii=False)
            out.append(f"data: {obj}\n\n")
        return "".join(out).encode("utf-8")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return raw
    for ch in obj.get("choices") or []:
        msg = ch.get("message") or {}
        if isinstance(msg.get("content"), str):
            msg["content"] = post.apply(msg["content"])
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


RETRY_FAILED_VN = 300  # seconds before retrying a VN that failed to load


async def follow_client_vn(state: State, body: dict) -> dict:
    """Switch VN when the client names the current game: {"vndb_id": 11928} in the body.

    LunaTranslator can send the VNDB id of the game it is attached to (its
    library stores one per game), so the proxy follows game changes by itself.
    0/empty means "no game / no id": keep the current VN. The field is removed
    before the request goes upstream.
    """
    if not isinstance(body, dict) or "vndb_id" not in body:
        return body
    body = dict(body)
    raw = body.pop("vndb_id")
    if not raw or str(raw).strip() in ("0", "v0"):
        return body
    try:
        vid = vndb.normalize_vid(str(raw))
    except ValueError:
        log.warning("client sent an invalid vndb_id: %r", raw)
        return body
    failed = state.vn_failed.get(vid)
    if vid == state.vid or (failed and time.monotonic() - failed < RETRY_FAILED_VN):
        return body
    async with state.vn_lock:
        if vid == state.vid:
            return body
        log.info("Client switched game: %s -> %s", state.vid or "-", vid)
        try:
            await asyncio.to_thread(state.load_vn, vid)
        except (ValueError, OSError, vndb.VndbError) as e:
            state.vn_failed[vid] = time.monotonic()
            log.warning("could not load %s (%s); keeping %s", vid, e, state.vid or "no VN")
    return body


async def handle_chat(request: web.Request) -> web.StreamResponse:
    state = request.app[STATE]
    raw = await request.read()
    try:
        body = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return web.json_response({"error": {"message": "invalid JSON"}}, status=400)
    body = await follow_client_vn(state, body)
    state.stats["requests"] += 1
    t0 = time.monotonic()
    body, names, post = rewrite_body(body, state)
    if state.glossary is not None:
        state.stats["injected"] += 1
    log.info(
        "chat -> %s | glossary: %s%s%s",
        body.get("model", "?"),
        ", ".join(names) if names else "-",
        f" | pronouns: {'she' if post.gender == 'f' else 'he'}" if post.gender else "",
        f" | speaker: {post.speaker.label or '-'}" if post.speaker else "",
    )
    if state.settings.debug:
        log.debug("request body:\n%s", json.dumps(body, ensure_ascii=False, indent=2))
    resp = await _forward(
        request, "/chat/completions", json.dumps(body, ensure_ascii=False).encode("utf-8"), post
    )
    log.debug("done in %.2fs", time.monotonic() - t0)
    return resp


async def handle_passthrough(request: web.Request) -> web.StreamResponse:
    data = await request.read() if request.can_read_body else None
    return await _forward(request, "/" + request.match_info["tail"], data)


# ---- control endpoints


def _status(state: State) -> dict:
    s = state.settings
    return {
        "vn": state.vid,
        "title": state.title,
        "characters": len(state.glossary.characters) if state.glossary else 0,
        "custom_terms": len(state.glossary.custom) if state.glossary else 0,
        "upstream": s.upstream,
        "model_override": s.model,
        "mode": s.mode,
        "format": s.format,
        "fix_pronouns": s.fix_pronouns,
        "reasoning": s.reasoning,
        "honorifics": s.honorifics,
        "speaker": s.speaker,
        "spoilers": s.spoilers,
        **state.stats,
    }


async def handle_status(request: web.Request) -> web.Response:
    return web.json_response(_status(request.app[STATE]))


async def handle_set_vn(request: web.Request) -> web.Response:
    state = request.app[STATE]
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid JSON"}, status=400)
    vid = data.get("vndb_id")
    try:
        await asyncio.to_thread(state.load_vn, vid, bool(data.get("refresh")))
    except (ValueError, vndb.VndbError) as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response(_status(state))


async def handle_preview(request: web.Request) -> web.Response:
    state = request.app[STATE]
    text = request.query.get("text", "")
    s = state.settings
    if s.format == "plamo":
        prompt = preview_plamo(state.glossary, text, s.traits, s.target_lang, s.honorifics)
    elif s.format in instruct.FORMATS:
        prompt = preview_instruct(
            s.format, state.glossary, text, s.traits, s.target_lang, s.honorifics
        )
    else:
        block = render_selection(state.glossary.match(text), s.traits) if state.glossary else ""
        prompt = build_system_prompt(system_base(s), block, None, "replace")
    return web.Response(text=prompt, content_type="text/plain", charset="utf-8")


def preview_plamo(
    glossary: Glossary | None,
    text: str,
    traits: bool,
    target_lang: str,
    honorifics: str = "keep",
) -> str:
    pairs, context = [], ""
    if glossary is not None:
        sel = glossary.match(text)
        pairs = plamo.glossary_pairs(glossary, sel, text)
        context = plamo.context_text(sel) if traits else ""
    pairs = with_address_pairs(pairs, text, honorifics)
    prompt = plamo.build_prompt([], text, pairs, context, target_lang=target_lang)
    return prompt.replace(plamo.TAG, "\n" + plamo.TAG).strip()


def preview_instruct(
    fmt: str,
    glossary: Glossary | None,
    text: str,
    traits: bool,
    target_lang: str,
    honorifics: str = "keep",
) -> str:
    sel = glossary.match(text) if glossary is not None else None
    return instruct.build_prompt(fmt, glossary, sel, text, [], target_lang, traits, honorifics)


def build_app(state: State) -> web.Application:
    app = web.Application(client_max_size=32 * 1024 * 1024)
    app[STATE] = state

    async def session_ctx(app: web.Application):
        app[SESSION] = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10), auto_decompress=True
        )
        yield
        await app[SESSION].close()

    app.cleanup_ctx.append(session_ctx)
    app.router.add_get("/status", handle_status)
    app.router.add_get("/health", handle_status)
    app.router.add_post("/vn", handle_set_vn)
    app.router.add_get("/preview", handle_preview)
    app.router.add_post("/v1/chat/completions", handle_chat)
    app.router.add_route("*", "/v1/{tail:.*}", handle_passthrough)
    return app
