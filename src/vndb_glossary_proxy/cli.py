"""Command-line interface."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import __version__, vndb
from .glossary import Glossary, render_selection
from .prompt import base_prompt, build_system_prompt
from .store import Store

FORMATS = ("openai", "plamo", "hymt", "index")


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--honorifics",
        choices=("keep", "english"),
        default="keep",
        help="keep (default): -san/-chan and onii-chan/senpai stay in romaji. "
        "english: natural English instead (Akari, big brother)",
    )
    p.add_argument("--data-dir", help="where VN data is cached (env VGP_DATA_DIR)")
    p.add_argument(
        "--spoilers",
        type=int,
        choices=(0, 1, 2),
        default=0,
        help="VNDB spoiler level for genders/traits/characters (default 0)",
    )


def _store(args) -> Store:
    return Store(args.data_dir) if args.data_dir else Store()


def cmd_fetch(args) -> int:
    store = _store(args)
    for raw in args.vn:
        vid = vndb.normalize_vid(raw)
        rec = store.fetch(vid)
        chars = vndb.parse_characters(rec["characters"], vid, args.spoilers)
        print(f"{vid}: {rec['title']}  ({len(chars)} characters) -> {store.vn_path(vid)}")
    return 0


def cmd_list(args) -> int:
    rows = _store(args).list()
    if not rows:
        print("No VNs cached yet. Run: vgp fetch v12345")
        return 0
    for r in rows:
        terms = "  +terms" if r["terms"] else ""
        print(f"{r['vndb_id']:>8}  {r['characters']:>3} chars  {r['title']}{terms}")
    return 0


def cmd_show(args) -> int:
    store = _store(args)
    vid = vndb.normalize_vid(args.vn)
    rec = store.get(vid)
    chars = vndb.parse_characters(rec["characters"], vid, args.spoilers)
    g = Glossary(chars, store.load_terms(vid), memory=0, always_include_protagonist=False)
    if args.text is not None:
        sel = g.match(args.text)
    else:
        from .glossary import Selection

        sel = Selection(chars, g.custom)
    if args.format == "plamo":
        from .proxy import preview_plamo

        print(preview_plamo(g, args.text or "", not args.no_traits, "en", args.honorifics))
        return 0
    if args.format in ("hymt", "index"):
        from .proxy import preview_instruct

        print(
            preview_instruct(
                args.format, g, args.text or "", not args.no_traits, "en", args.honorifics
            )
        )
        return 0
    block = render_selection(sel, not args.no_traits)
    full = build_system_prompt(base_prompt(args.honorifics), block)
    print(full if args.full else (block or "(no matches)"))
    return 0


def cmd_serve(args) -> int:
    from aiohttp import web

    from .proxy import Settings, State, build_app

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    base = None
    if args.prompt_file:
        with open(args.prompt_file, encoding="utf-8") as f:
            base = f.read()
    settings = Settings(
        upstream=args.upstream.rstrip("/"),
        api_key=args.api_key or os.environ.get("VGP_API_KEY") or None,
        model=args.model,
        mode=args.mode,
        format=args.format,
        target_lang=args.target_lang,
        fix_pronouns=args.fix_pronouns,
        reasoning=args.reasoning,
        honorifics=args.honorifics,
        speaker=args.speaker,
        spoilers=args.spoilers,
        memory=args.memory,
        traits=not args.no_traits,
        base_prompt=base,
        debug=args.debug,
    )
    state = State(settings, _store(args))
    try:
        state.load_vn(args.vn)
    except (ValueError, vndb.VndbError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    url = f"http://{args.host}:{args.port}"
    print(f"vndb-glossary-proxy {__version__}")
    print(f"  VN:        {state.vid or '(none — glossary off, base prompt only)'} {state.title}")
    print(f"  Upstream:  {settings.upstream}{'  (API key set)' if settings.api_key else ''}")
    mode = {
        "plamo": "plamo (PFML3 prompt)",
        "hymt": "hymt (Hy-MT3 translation prompt)",
        "index": "index (Index-Translate instTrans prompt)",
    }.get(settings.format, settings.mode)
    print(f"  Mode:      {mode}{'  model=' + settings.model if settings.model else ''}")
    print(f"  Listening: {url}  ->  set your client's API base to {url}/v1")
    print(f'  Switch VN: curl -X POST {url}/vn -d \'{{"vndb_id":"v12345"}}\'')
    web.run_app(build_app(state), host=args.host, port=args.port, print=None)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vgp",
        description="OpenAI-compatible proxy that adds VNDB character glossaries "
        "to visual-novel translation requests.",
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the proxy")
    s.add_argument("--vn", help="VNDB id to load at startup (fetched if not cached)")
    s.add_argument(
        "--upstream",
        default=os.environ.get("VGP_UPSTREAM", "http://127.0.0.1:1234/v1"),
        help="OpenAI-compatible base URL incl. /v1 (default: LM Studio, env VGP_UPSTREAM)",
    )
    s.add_argument("--api-key", help="bearer key for the upstream (env VGP_API_KEY)")
    s.add_argument("--model", help="force this model name, ignoring the client's")
    s.add_argument(
        "--mode",
        choices=("replace", "append"),
        default="replace",
        help="replace the client's system prompt (default) or append the glossary to it",
    )
    s.add_argument(
        "--format",
        choices=FORMATS,
        default="openai",
        help="openai: system-prompt glossary for chat models (default). "
        "plamo: native PFML3 glossary/context for PLaMo 3 Translate. "
        "hymt: Tencent Hy-MT3 translation prompt. "
        "index: bilibili Index-Translate instTrans prompt",
    )
    s.add_argument(
        "--target-lang",
        default="en",
        help="target language code for the plamo/hymt/index formats (default en)",
    )
    s.add_argument(
        "--fix-pronouns",
        action="store_true",
        help="swap he/she in replies when the line's only named characters share a gender "
        "(for models that ignore gender hints, e.g. PLaMo). Disables live streaming.",
    )
    s.add_argument(
        "--speaker",
        choices=("given", "source", "full", "none"),
        default="given",
        help="how speaker names are shown, e.g. for 【深町 悟】: given (default) Satoru, "
        "source as the game writes it, full Fukamachi Satoru, none: dialogue only",
    )
    s.add_argument(
        "--reasoning",
        choices=("auto", "off", "keep"),
        default="auto",
        help="off: ask thinking models (Gemma 4, Qwen...) to answer without thinking first. "
        "keep: send the client's settings unchanged. auto (default): off for local "
        "backends (LM Studio, llama.cpp), keep for cloud APIs",
    )
    s.add_argument("--prompt-file", help="custom base prompt (replaces the built-in one)")
    s.add_argument(
        "--memory",
        type=int,
        default=5,
        help="keep characters seen in the last N lines in the glossary (default 5)",
    )
    s.add_argument("--no-traits", action="store_true", help="omit personality/role hints")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=5678)
    s.add_argument("--debug", "-d", action="store_true", help="log full request bodies")
    _add_common(s)
    s.set_defaults(func=cmd_serve)

    f = sub.add_parser("fetch", help="download (or refresh) VN character data from VNDB")
    f.add_argument("vn", nargs="+")
    _add_common(f)
    f.set_defaults(func=cmd_fetch)

    ls = sub.add_parser("list", help="list cached VNs")
    _add_common(ls)
    ls.set_defaults(func=cmd_list)

    sh = sub.add_parser("show", help="print the glossary (optionally only for a given line)")
    sh.add_argument("vn")
    sh.add_argument("text", nargs="?", help="Japanese line: show only what would be sent for it")
    sh.add_argument("--full", action="store_true", help="print the full system prompt")
    sh.add_argument("--no-traits", action="store_true")
    sh.add_argument(
        "--format",
        choices=FORMATS,
        default="openai",
        help="show the prompt in this format (default openai)",
    )
    _add_common(sh)
    sh.set_defaults(func=cmd_show)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 0
    except (ValueError, vndb.VndbError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
