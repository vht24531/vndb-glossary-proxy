"""Speaker names: find them in the source line, render them ourselves.

VN text hooks deliver the speaker in several shapes:
- one line, 深町かおり「…」
- a separate name hook, which Luna joins to the text hook with a line break in
  hook-selection order: 「…」\\n【深町 かおり】 or 【深町 かおり】\\n「…」
- the dialogue itself can span several lines when the game breaks it:
  「うん。悟くんも大人っぽくなったなぁ、って\\n思っていたの」\\n【深町 かおり】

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


def split(text: str, glossary: Glossary | None = None) -> tuple[str, str] | None:
    """(name_ja, dialogue) if the message has a speaker name, else None."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) >= 2:
        # Name hook first or last; everything else is the dialogue.
        for name_i, rest in ((len(lines) - 1, lines[:-1]), (0, lines[1:])):
            name = name_line(lines[name_i], glossary)
            if name and not any(name_line(r, glossary) for r in rest):
                return name, _join_dialogue(rest)
        return None
    if len(lines) == 1:
        m = _INLINE.match(lines[0])
        if m and lines[0].count("「") + lines[0].count("『") == 1:
            return m.group(1), m.group(2)
    return None


def merged(text: str, glossary: Glossary | None = None) -> str:
    """The message as one Name「…」 line (unchanged when it has no speaker)."""
    sp = split(text, glossary)
    return f"{sp[0]}{sp[1]}" if sp else text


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
