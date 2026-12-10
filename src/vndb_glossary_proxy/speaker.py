"""Speaker names: find them in the source line, render them ourselves.

VN text hooks deliver the speaker in several shapes, and Luna's settings change
them again (Filter Line Breaks joins lines with a space or nothing, the
multi-hook separator is a line break by default). All of these are the same line:

    深町かおり「…」
    「…」\\n【深町 かおり】         【深町 かおり】\\n「…」
    「…」 【深町 かおり】           【深町 かおり】「…」
    「うん。…って\\n思っていたの」\\n【深町 かおり】   (the game broke the sentence)

normalize() first removes the layout differences (game line breaks, the spaces
Filter Line Breaks puts between Japanese text), so the result doesn't depend on
the game or on Luna's settings.

parse() finds the name and the dialogue. For a known character the proxy
sends only the dialogue to the model and puts the name in front of the reply
itself (--speaker source|given|full|none), so every model and every line
shows the speaker the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .glossary import Glossary, Term, name_terms
from .vndb import Character

MODES = ("given", "source", "full", "none")

# A whole line that is only a bracketed name: 【深町 かおり】, 〔悟〕, [Kaori], 【？？？】.
_BRACKET_NAME = re.compile(
    r"^\s*[【〔［\[]\s*([^【】〔〕［］\[\]「」『』。、\n]{1,16}?)\s*[】〕］\]]\s*$"
)
# Name「…」 on one line, nothing after the closing bracket. ？？？ (unknown speaker)
# is a name too; other punctuation means narration (そう言って「…」と答えた。).
_INLINE = re.compile(
    r"^\s*([^\s「『」』。、！？!?…【】]{1,12}|[？?・･]{1,6})\s*([「『].*[」』])\s*$", re.S
)
_UNKNOWN = re.compile(r"^[？?・･…]+$")

_OPEN = "【〔［["
_CLOSE = "】〕］]"
_NOT_NAME = re.escape(_OPEN + _CLOSE) + "「」『』。、\n"
_BR = rf"[{re.escape(_OPEN)}]\s*([^{_NOT_NAME}]{{1,16}}?)\s*[{re.escape(_CLOSE)}]"
# One line: 「…」 【name】 or 【name】 「…」 (Filter Line Breaks on, or a game that
# prints both together). The quote must be the whole rest of the line, so
# narration「…」【name】 is left alone.
_QUOTE_THEN_NAME = re.compile(rf"^\s*([「『].*[」』])\s*{_BR}\s*$", re.S)
_NAME_THEN_TEXT = re.compile(rf"^\s*{_BR}\s*(\S.*)$", re.S)
# Narration and a speaker line merged into one message: 「…」【name】 at the end.
_TAIL_SPEAKER = re.compile(rf"^(.*?[。！？!?…）)」』])\s*([「『][^「『]*[」』])\s*{_BR}\s*$", re.S)

# Text after the last sentence end: 「…」教師, …出来る。教師, …なかった。拓海生徒D生徒E拓海.
# A name hook's output (with no brackets) ends up there when Luna merges hooks,
# and while skipping it collects the names of several lines at once.
_SENT_END = "。！？!?…」』）)"
_HIRAGANA = re.compile(r"[\u3041-\u309f]")
_KANJI_OR_LATIN = re.compile(r"[\u3400-\u9fff\uf900-\ufaffA-Za-zＡ-Ｚａ-ｚ]")
_PUNCT = re.compile(r"[、。，．,.!?！？…‥「」『』（）()〈〉《》【】〔〕［］\[\]：:・\s]")


def _tail(flat: str) -> tuple[str, str] | None:
    """(text up to the last sentence end, what follows) or None."""
    i = max(flat.rfind(ch) for ch in _SENT_END)
    if i < 0 or i == len(flat) - 1:
        return None
    return flat[: i + 1], flat[i + 1 :]


def _segments(rest: str, glossary: Glossary | None) -> bool:
    """True if `rest` is a run of character name forms (拓海, 深町かおり...)."""
    if glossary is None:
        return False
    forms = sorted({t.ja for t in glossary.terms if t.char is not None}, key=len, reverse=True)
    i = 0
    while i < len(rest):
        f = next((f for f in forms if rest.startswith(f, i)), None)
        if f is None:
            return False
        i += len(f)
    return True


def stray_names(rest: str, glossary: Glossary | None) -> bool:
    """Does `rest` look like name-hook output rather than text?

    Known character names, or a short label without kana-only words or
    punctuation (教師, 生徒D). Katakana-only (ガチャ) and hiragana words stay
    text, so sound effects after a sentence are never dropped.
    """
    if not rest or len(rest) > 16 or _PUNCT.search(rest):
        return False
    if _segments(rest, glossary):
        return True
    return not _HIRAGANA.search(rest) and bool(_KANJI_OR_LATIN.search(rest)) and len(rest) <= 12


# CJK text, kana, full-width punctuation and brackets: no spaces between these.
_CJK = r"\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef【】〔〕「」『』"
_CJK_GAP = re.compile(rf"(?<=[{_CJK}]) +(?=[{_CJK}])")


def normalize(text: str) -> str:
    """One line, no layout: the same text whatever the game or Luna settings.

    Line breaks inside a message are layout (the game wrapping a sentence, or
    Luna joining hooks), so lines are joined - without a space between
    Japanese text, with one between Latin words. Spaces that Filter Line
    Breaks put between Japanese text go too. A name hook on its own line is
    kept apart by split() before this is applied.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return text
    out = lines[0]
    for ln in lines[1:]:
        latin = out[-1].isascii() and out[-1].isalnum() and ln[0].isascii() and ln[0].isalnum()
        out += (" " if latin else "") + ln
    return _CJK_GAP.sub("", out)


@dataclass
class Speaker:
    name_ja: str  # as the source writes it, spaces removed
    dialogue: str  # the line without the name, 「…」 kept
    label: str | None = None  # English label for the chosen mode; None = model decides
    character: Character | None = None
    english_forms: set[str] = field(default_factory=set)  # names a model might prepend

    @property
    def known(self) -> bool:
        return self.label is not None


def name_line(line: str, glossary: Glossary | None = None) -> str | None:
    """The name if `line` is nothing but a speaker name, else None.

    Bracketed names always count. A bare line counts only when it is exactly a
    known character name form (深町かおり), so ordinary one-word lines stay text.
    """
    m = _BRACKET_NAME.match(line)
    if m:
        return "".join(m.group(1).split())
    flat = "".join(line.split())
    if glossary is not None and 0 < len(flat) <= 12:
        if any(t.ja == flat for t in glossary.terms):
            return flat
    return None


def _join_dialogue(lines: list[str]) -> str:
    """Game line breaks inside one sentence: join without a space (Japanese)."""
    said = "".join(ln.strip() for ln in lines)
    if not said.startswith(("「", "『", "（", "(")):
        said = f"「{said}」"
    return said


def _one_quote(said: str) -> bool:
    return said.count("「") + said.count("『") == 1


def _is_speech(said: str) -> bool:
    """Only a quote (「…」「…」), or bare text without quotes: not narration + quote."""
    if not any(q in said for q in "「『」』"):
        return True
    return said[0] in "「『" and said[-1] in "」』"


def split(text: str, glossary: Glossary | None = None) -> tuple[str, str] | None:
    """(name_ja, dialogue) if the message has a speaker name, else None."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 2:
        # A name line first or last (separate name hook); the rest is the dialogue.
        for name_i, rest in ((len(lines) - 1, lines[:-1]), (0, lines[1:])):
            name = name_line(lines[name_i], glossary)
            said = normalize("\n".join(rest))
            if name and not any(name_line(r, glossary) for r in rest) and _is_speech(said):
                return name, _join_dialogue([said])
    flat = normalize(text)
    m = _QUOTE_THEN_NAME.match(flat)
    if m:
        return "".join(m.group(2).split()), m.group(1)
    m = _NAME_THEN_TEXT.match(flat)
    if m and not any(ch in m.group(2) for ch in _OPEN):
        return "".join(m.group(1).split()), _join_dialogue([m.group(2)])
    t = _tail(flat)
    if t and t[0][0] in "「『" and _is_speech(t[0]) and _one_quote(t[0]):
        if stray_names(t[1], glossary) and (name_line(t[1], glossary) or len(t[1]) <= 8):
            return t[1], t[0]  # 「…」教師: the name hook of this very line
    m = _INLINE.match(flat)
    if m and flat.count("「") + flat.count("『") == 1:
        return m.group(1), m.group(2)
    return None


def merged(text: str, glossary: Glossary | None = None) -> str:
    """The message as one line: Name「…」 when it has a speaker, else normalize()d."""
    sp = split(text, glossary)
    if sp:
        return f"{sp[0]}{sp[1]}"
    flat = normalize(text)
    m = _TAIL_SPEAKER.match(flat)
    if m:  # keep the narration, put the name before its quote; the model writes it
        return f"{m.group(1)}{''.join(m.group(3).split())}{m.group(2)}"
    t = _tail(flat)
    if t and stray_names(t[1], glossary):
        head, rest = t
        q = max(head.rfind("「"), head.rfind("『"))
        single = name_line(rest, glossary) or len(rest) <= 8
        if q > 0 and head[-1] in "」』" and _one_quote(head[q:]) and single:
            return f"{head[:q]}{rest}{head[q:]}"  # narration, then 教師「…」
        # Several lines merged (fast skipping): the names belong to other lines.
        return head
    return flat


def _terms_for(name_ja: str, glossary: Glossary) -> list[Term]:
    return [t for t in glossary.terms if t.ja == name_ja and t.char is not None]


def _given(c: Character) -> str:
    for t in name_terms(c):
        if t.kind == "given" and t.en:
            return t.en
    return c.name


def parse(text: str, glossary: Glossary | None, mode: str = "given") -> Speaker | None:
    """Find the speaker and decide the English label.

    label stays None when the proxy can't name the speaker itself (a name not
    in VNDB, e.g. 店員): the model then sees Name「…」 and writes the name.
    """
    found = split(text, glossary)
    if not found:
        return None
    name_ja, dialogue = found
    sp = Speaker(name_ja, dialogue)
    if _UNKNOWN.match(name_ja):
        sp.label = "???"
        return sp
    if glossary is None:
        return sp
    terms = _terms_for(name_ja, glossary)
    chars = {t.char.id: t.char for t in terms}
    if not chars:
        return sp
    term = terms[0]
    source = term.en or _given(term.char)
    if len(chars) == 1:
        c = term.char
        sp.character = c
        sp.label = {"given": _given(c), "full": c.name, "source": source}.get(mode, source)
        sp.english_forms = {f for f in (c.name, _given(c), source) if f}
        sp.english_forms |= {t.en for t in name_terms(c) if t.en}
        parts = c.name.split()
        if len(parts) == 2:
            sp.english_forms.add(f"{parts[1]} {parts[0]}")
    else:
        # Same family name for several characters (深町): only the source form is safe.
        sp.label = source
        sp.english_forms = {source}
    return sp


_LEADING_NAME = re.compile(r"^\s*([^\n:：\"“「『]{1,40}?)\s*[:：]\s*")
_OPENERS = ('"', "“", "'", "‘", "「", "『", "(", "（", "*")


def finish(reply: str, sp: Speaker, mode: str) -> str:
    """Put the speaker label in front of the model's reply (or none)."""
    text = reply.strip()
    m = _LEADING_NAME.match(text)
    if m and m.group(1).strip().lower() in {f.lower() for f in sp.english_forms | {sp.label}}:
        text = text[m.end() :]  # the model added the name anyway
    if mode == "none" or not sp.label:
        return text
    if text and not text.startswith(_OPENERS) and sp.dialogue.startswith(("「", "『")):
        text = f'"{text}"'
    return f"{sp.label}: {text}"
