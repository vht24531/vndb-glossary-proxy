"""PLaMo 3 Translate support (--format plamo).

PLaMo 3 Translate is a translation-only model with its own prompt format
(PFML3) and native glossary/context fields; it ignores instructions and its
chat template rejects ordinary system prompts. Its GGUF chat template passes a
user message that starts with the PFML3 header through unchanged, so we build
the complete PFML3 prompt here and send it as the only user message. That
works through /v1/chat/completions on LM Studio, llama.cpp and Ollama.

Layout (from the model card): dataset, context, previous input/output pairs,
glossary, current input, output.
"""

from __future__ import annotations

import re

from .glossary import Glossary, Selection, name_terms

TAG = "<|plamo:tag|>"
MSG = "<|plamo:msg|>"
KEY = "<|plamo:key|>"
VAL = "<|plamo:val|>"
INDEX = "<|plamo:index|>"
ITEM = "<|plamo:item|>"
HEADER = f"{TAG}dataset{MSG}translation"
STOP = ["<|plamo:tag|>", "<|plamo:bos|>"]


_TRAILING_CONTROL = re.compile(r"(?:\s*<\|plamo:(?:tag|bos)\|>)+\s*$")


def clean(text: str) -> str:
    """Source text must not contain PFML control tokens."""
    return text.replace("<|plamo:", "<|plamo_")


def clean_output(text: str) -> str:
    """A previous translation going back in as history.

    The model card: if <|plamo:tag|> or <|plamo:bos|> remains at the end of a
    translation, remove it so exactly one <|plamo:tag|> separates it from the
    next input. Anything else that looks like a control token is neutralised.
    """
    return clean(_TRAILING_CONTROL.sub("", text))


def glossary_pairs(glossary: Glossary, sel: Selection, current: str) -> list[tuple[str, str]]:
    """Name forms of selected characters + matching custom terms, as (ja, en).

    One-character forms (灯 = Akari) are only included when the current line
    uses them as a name, otherwise 灯を消して would get "Akari" forced into it.
    """
    pairs: dict[str, str] = {}
    for c in sel.characters:
        for t in name_terms(c):
            if not t.en or t.ja in pairs:
                continue
            if len(t.ja) == 1 and not glossary.occurs(t.ja, current):
                continue
            pairs[t.ja] = t.en
    for ct in sel.custom:
        pairs.setdefault(ct.ja, ct.en)
    return list(pairs.items())


def context_text(sel: Selection) -> str:
    """Who-is-who note for PLaMo's context field.

    Short and in Japanese, the form PLaMo reacted to best in tests. It does
    NOT reliably fix pronouns in subject-less lines (2B and 8B both ignore
    it there); that is what pronouns.py / --fix-pronouns is for.
    """
    tags = {"m": "男性、彼", "f": "女性、彼女", "o": "ノンバイナリー、they"}
    people = []
    for c in sel.characters:
        jp = "".join(c.original.split()) or c.name
        tag = tags.get(c.gender or "")
        people.append(f"{jp}（{tag}）" if tag else jp)
    return "登場人物：" + "、".join(people) if people else ""


def build_prompt(
    history: list[tuple[str, str]],
    current: str,
    pairs: list[tuple[str, str]],
    context: str = "",
    source_lang: str = "ja",
    target_lang: str = "en",
) -> str:
    out = [HEADER]
    if context:
        out.append(f"{TAG}context{MSG}{clean(context)}")
    src_attr = f"{KEY}lang{VAL}{source_lang}" if source_lang else ""
    tgt_attr = f"{KEY}lang{VAL}{target_lang}"
    for src, tgt in history:
        out.append(f"{TAG}input{src_attr}{MSG}{clean(src)}")
        out.append(f"{TAG}output{tgt_attr}{MSG}{clean_output(tgt)}")
    if pairs:
        out.append(
            f"{TAG}glossary" + "".join(f"{INDEX}{clean(j)}{ITEM}{clean(e)}" for j, e in pairs)
        )
    out.append(f"{TAG}input{src_attr}{MSG}{clean(current)}")
    out.append(f"{TAG}output{tgt_attr}{MSG}")
    return "".join(out)


def split_turns(messages: list[dict], text_of) -> tuple[list[tuple[str, str]], str]:
    """Client messages -> ([(source, translation), ...], current source).

    System messages are dropped. A trailing assistant message (a client
    "prefill") is dropped. Unpaired turns are skipped.
    """
    turns = [
        (m.get("role"), text_of(m)) for m in messages if m.get("role") in ("user", "assistant")
    ]
    while turns and turns[-1][0] == "assistant":
        turns.pop()
    if not turns:
        return [], ""
    current = turns[-1][1]
    history = []
    prev = turns[:-1]
    i = 0
    while i + 1 < len(prev):
        if prev[i][0] == "user" and prev[i + 1][0] == "assistant":
            history.append((prev[i][1], prev[i + 1][1]))
            i += 2
        else:
            i += 1
    return history, current
