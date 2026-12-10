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

from . import instruct, plamo, pronouns, vndb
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
class Settings:
    upstream: str = "http://127.0.0.1:1234/v1"
    api_key: str | None = None
    model: str | None = None
    mode: str = "replace"  # replace | append
    format: str = "openai"  # openai | plamo | hymt | index
    target_lang: str = "en"
    fix_pronouns: bool = False  # rewrite he/she in replies (see pronouns.py)
    honorifics: str = "keep"  # keep: -chan, onii-chan in romaji | english: natural English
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


def rewrite_body_plamo(body: dict, state: State) -> tuple[dict, list[str], str | None]:
    """Turn a chat request into a single PFML3 prompt for PLaMo 3 Translate."""
    s = state.settings
    history, current = plamo.split_turns(body["messages"], message_text)
    pairs: list[tuple[str, str]] = []
    context = ""
    names: list[str] = []
    fix = None
    if state.glossary is not None and current and s.fix_pronouns:
        fix, why = pronouns.plan_fix(state.glossary, current, [src for src, _ in history])
        log.debug("pronoun fix: %s (%s)", fix, why)
    if state.glossary is not None and current:
        turns = [src for src, _ in history] + [current]
        sel = _select(state, turns)
        pairs = plamo.glossary_pairs(state.glossary, sel, current)
        if s.traits:
            context = plamo.context_text(sel)
        names = [c.name for c in sel.characters] + [t.ja for t in sel.custom]
    pairs = with_address_pairs(pairs, current, s.honorifics)
    prompt = plamo.build_prompt(history, current, pairs, context, target_lang=s.target_lang)
    body = dict(body)
    body["messages"] = [{"role": "user", "content": prompt}]
    stop = body.get("stop")
    stop = [stop] if isinstance(stop, str) else list(stop or [])
    body["stop"] = stop + [t for t in plamo.STOP if t not in stop]
    if s.model:
        body["model"] = s.model
    return body, names, fix


def rewrite_body_instruct(body: dict, state: State) -> tuple[dict, list[str], str | None]:
    """One user message in Hy-MT3's / Index-Translate's trained template."""
    s = state.settings
    history, current = plamo.split_turns(body["messages"], message_text)
    sel = None
    names: list[str] = []
    fix = None
    if state.glossary is not None and current:
        turns = [src for src, _ in history] + [current]
        sel = _select(state, turns)
        # Only people named in these lines: the always-included protagonist
        # makes small translation models pick his pronoun for everyone.
        named_text = "\n".join(turns[-CONTEXT_USER_MESSAGES:])
        named = {c.id for c in state.glossary.match(named_text).characters}
        sel.characters = [c for c in sel.characters if c.id in named]
        names = [c.name for c in sel.characters] + [t.ja for t in sel.custom]
        if s.fix_pronouns:
            fix, _ = pronouns.plan_fix(state.glossary, current, [src for src, _ in history])
    prompt = instruct.build_prompt(
        s.format, state.glossary, sel, current, history, s.target_lang, s.traits, s.honorifics
    )
    body = dict(body)
    body["messages"] = [{"role": "user", "content": prompt}]
    if s.format == "index":
        # The model card disables thinking; LM Studio ignores unknown fields.
        body = disable_thinking(body)
    if s.model:
        body["model"] = s.model
    return body, names, fix


def rewrite_body(body: dict, state: State) -> tuple[dict, list[str], str | None]:
    """Return (request body with our prompt, matched names, pronoun fix 'm'/'f'/None)."""
    s = state.settings
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body, [], None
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
    newest = next((message_text(m) for m in reversed(rest) if m.get("role") == "user"), "")
    block = "\n\n".join(p for p in (block, address_block(state, newest), speaker_note(newest)) if p)

    fix = None
    if state.glossary is not None and s.fix_pronouns:
        turns = [message_text(m) for m in rest if m.get("role") == "user"]
        if turns:
            fix, _ = pronouns.plan_fix(state.glossary, turns[-1], turns[:-1])

    system = build_system_prompt(system_base(s), block, client_system or None, s.mode)
    body = dict(body)
    body["messages"] = [{"role": "system", "content": system}] + rest
    if thinking_off(s):
        body = disable_thinking(body)
    if s.model:
        body["model"] = s.model
    return body, names, fix


# Name「…」 with nothing after the closing bracket: a speaker label. そう言って「はい」と
# 答えた。 is narration (text follows 」) and gets no label.
_SPEAKER_RE = re.compile(r"^\s*([^\s「『」』。、！？!?…]{1,12})\s*([「『]).*([」』])\s*$", re.S)

# A whole line that is only a bracketed name: 【深町 かおり】, 〔悟〕, [Kaori].
_NAME_LINE_RE = re.compile(
    r"^\s*[【〔［\[]\s*([^【】〔〕［］\[\]「」『』。、！？!?…\n]{1,16}?)\s*[】〕］\]]\s*$"
)


def name_of(line: str, glossary: Glossary | None = None) -> str | None:
    """The speaker name if `line` is nothing but a name, else None.

    Bracketed names always count. A bare line counts only when it is exactly a
    known character name form (深町かおり), so ordinary one-word lines stay text.
    """
    m = _NAME_LINE_RE.match(line)
    if m:
        return "".join(m.group(1).split())
    flat = "".join(line.split())
    if glossary is not None and 0 < len(flat) <= 12:
        if any(t.ja == flat for t in glossary.terms):
            return flat
    return None


def merge_name_line(text: str, glossary: Glossary | None = None) -> str:
    """Join a name hook and a text hook into one speaker line.

    Games that send the name and the dialogue as separate hooks reach us as two
    lines joined by Luna (in the order the hooks were selected), e.g.
    「今日の朝食は…」\\n【深町 かおり】. Turn that into 深町かおり「今日の朝食は…」
    so every format sees an ordinary Name「…」 line.
    """
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) != 2:
        return text
    for name_i, text_i in ((1, 0), (0, 1)):
        name = name_of(lines[name_i], glossary)
        if name and name_of(lines[text_i], glossary) is None:
            said = lines[text_i].strip()
            if not said.startswith(("「", "『")):
                said = f"「{said}」"
            return f"{name}{said}"
    return text


def merge_name_lines(body: dict, glossary: Glossary | None) -> dict:
    """merge_name_line() on every user message (history too)."""
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return body
    out = []
    for m in msgs:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            merged = merge_name_line(m["content"], glossary)
            if merged != m["content"]:
                m = {**m, "content": merged}
        out.append(m)
    return {**body, "messages": out}


def speaker_note(line: str) -> str:
    """Say per line whether it has a speaker name, so none gets invented.

    With only the general rule, Gemma 4 prefixed a line with no speaker
    (熊取さん、護衛お願いね。) with the protagonist's name from the character list.
    """
    m = _SPEAKER_RE.match(line)
    if m and line.count("「") + line.count("『") == 1:
        return f'# This line\nIt starts with the speaker name {m.group(1)}: write it as Name: "…".'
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
    request: web.Request, path: str, data: bytes | None, fix: str | None = None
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
    if fix and up.status == 200:
        try:
            raw = await up.read()
        finally:
            up.release()
        fixed = fix_response(raw, fix, up.headers.get("Content-Type", ""))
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


def fix_response(raw: bytes, gender: str, content_type: str) -> bytes:
    """Apply the pronoun fix to a complete chat completion (JSON or SSE)."""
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
        new = pronouns.apply_fix(full, gender)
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
            msg["content"] = pronouns.apply_fix(msg["content"], gender)
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


async def handle_chat(request: web.Request) -> web.StreamResponse:
    state = request.app[STATE]
    raw = await request.read()
    try:
        body = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return web.json_response({"error": {"message": "invalid JSON"}}, status=400)
    state.stats["requests"] += 1
    t0 = time.monotonic()
    body, names, fix = rewrite_body(body, state)
    if state.glossary is not None:
        state.stats["injected"] += 1
    log.info(
        "chat -> %s | glossary: %s%s",
        body.get("model", "?"),
        ", ".join(names) if names else "-",
        f" | pronouns: {'she' if fix == 'f' else 'he'}" if fix else "",
    )
    if state.settings.debug:
        log.debug("request body:\n%s", json.dumps(body, ensure_ascii=False, indent=2))
    resp = await _forward(
        request, "/chat/completions", json.dumps(body, ensure_ascii=False).encode("utf-8"), fix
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
