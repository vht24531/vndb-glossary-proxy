"""Name index + per-request glossary selection.

The point: VN text almost never uses full names. It says さつき, 朝倉さん,
悟くん. So each character is indexed under every Japanese form we can derive
(full name with/without space, family name, given name, Japanese aliases),
and for every request only the characters actually mentioned in the text get
sent to the model.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from .vndb import Character

# Kana, CJK ideographs, halfwidth katakana.
_JA_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]")
_SPACES_RE = re.compile(r"[\s\u3000]+")
_SPLIT_JA_RE = re.compile(r"[\s\u3000・･=＝]+")

# A one-character name (姫, 灯, 鈴, 翼) is also an ordinary word. Only treat it
# as a name when an honorific follows it.
HONORIFICS = (
    "さん",
    "ちゃん",
    "くん",
    "君",
    "様",
    "さま",
    "先輩",
    "せんぱい",
    "先生",
    "せんせい",
    "殿",
    "どの",
    "たん",
    "っち",
    "にゃん",
    "氏",
    "嬢",
    "姉",
    "兄",
    "ねえ",
    "にい",
    "ねぇ",
    "にぃ",
)


def is_japanese(s: str) -> bool:
    return bool(_JA_RE.search(s))


def squash(s: str) -> str:
    return _SPACES_RE.sub("", s)


@dataclass
class Term:
    """A Japanese surface form and how to render it."""

    ja: str
    en: str | None  # None = alias with no known reading; the model romanizes
    kind: str  # full | family | given | alias | custom
    char: Character | None = None
    note: str = ""


@dataclass
class CustomTerm:
    ja: str
    en: str
    note: str = ""


def name_terms(c: Character) -> list[Term]:
    terms: list[Term] = []
    if not c.original or not is_japanese(c.original):
        return terms
    full_ja = squash(c.original)
    terms.append(Term(full_ja, c.name or None, "full", c))

    original = c.original.strip()
    en_parts = c.name.split()
    if "・" in original or "･" in original or "=" in original or "＝" in original:
        # Foreign-style name, given name first: イリヤスフィール・フォン・アインツベルン.
        # Only the first part is reliably used on its own.
        ja_parts = [p for p in _SPLIT_JA_RE.split(original) if p]
        if len(ja_parts) > 1 and en_parts and len(ja_parts[0]) > 1:
            terms.append(Term(ja_parts[0], en_parts[0], "given", c))
    else:
        ja_parts = [p for p in _SPACES_RE.split(original) if p]
        if len(ja_parts) == 2 and len(en_parts) == 2:
            # VNDB writes Japanese names family-first in both scripts.
            terms.append(Term(ja_parts[0], en_parts[0], "family", c))
            terms.append(Term(ja_parts[1], en_parts[1], "given", c))

    for alias in c.aliases:
        if is_japanese(alias):
            ja = squash(alias)
            if ja and ja not in {t.ja for t in terms}:
                terms.append(Term(ja, None, "alias", c))
    return terms


def parse_terms_file(text: str) -> list[CustomTerm]:
    """Parse 'JA = EN  # note' lines. Blank lines and '#' comments are skipped."""
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        body, _, note = line.partition("#")
        if "=" not in body:
            raise ValueError(f"line {lineno}: expected 'JAPANESE = ENGLISH', got {line!r}")
        ja, en = (p.strip() for p in body.split("=", 1))
        if not ja or not en:
            raise ValueError(f"line {lineno}: empty side in {line!r}")
        out.append(CustomTerm(ja, en, note.strip()))
    return out


@dataclass
class Selection:
    characters: list[Character] = field(default_factory=list)
    custom: list[CustomTerm] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.characters or self.custom)


class Glossary:
    def __init__(
        self,
        characters: list[Character],
        custom: list[CustomTerm] | None = None,
        memory: int = 5,
        always_include_protagonist: bool = True,
    ):
        self.characters = characters
        self.custom = custom or []
        self.always_include_protagonist = always_include_protagonist
        self.terms: list[Term] = []
        for c in characters:
            self.terms.extend(name_terms(c))
        # Longest first so 朝倉さつき is reported before 朝倉.
        self.terms.sort(key=lambda t: -len(t.ja))
        self._recent: deque[set[str]] = deque(maxlen=max(memory, 0) or None)
        self._memory = memory

    # ------------------------------------------------------------ matching

    @staticmethod
    def occurs(term: str, text: str) -> bool:
        """Does `term` appear in (whitespace-squashed) `text` as a name?"""
        if len(term) > 1:
            return term in text
        start = 0
        while (i := text.find(term, start)) != -1:
            # お姫様 / ご主人様: honorific prefix means it's a word, not a name.
            prefixed = i > 0 and text[i - 1] in "おご御"
            if not prefixed and text.startswith(HONORIFICS, i + 1):
                return True
            start = i + 1
        return False

    def match(self, text: str) -> Selection:
        """Characters/custom terms mentioned in `text` (no memory applied)."""
        flat = squash(text)
        hit_ids: set[str] = set()
        for t in self.terms:
            if t.char.id not in hit_ids and self.occurs(t.ja, flat):
                hit_ids.add(t.char.id)
        chars = [c for c in self.characters if c.id in hit_ids]
        custom = [ct for ct in self.custom if self.occurs(squash(ct.ja), flat)]
        return Selection(chars, custom)

    def select(self, text: str) -> Selection:
        """match() plus recently seen characters and the protagonist."""
        sel = self.match(text)
        ids = {c.id for c in sel.characters}
        if self._memory > 0:
            recent = set().union(*self._recent) if self._recent else set()
            self._recent.append(set(ids))
            ids |= recent
        if self.always_include_protagonist:
            ids |= {c.id for c in self.characters if c.role == "main"}
        sel.characters = [c for c in self.characters if c.id in ids]
        return sel

    def reset_memory(self) -> None:
        self._recent.clear()


# ------------------------------------------------------------ address terms

# Name + honorific as one glossary entry, so 灯ちゃん comes out "Akari-chan",
# not "Akari" (translation models drop the honorific when only 灯 → Akari is given).
HONORIFIC_EN = {
    "さん": "san",
    "ちゃん": "chan",
    "くん": "kun",
    "君": "kun",
    "様": "sama",
    "さま": "sama",
    "先輩": "senpai",
    "せんぱい": "senpai",
    "先生": "sensei",
    "せんせい": "sensei",
    "殿": "dono",
    "どの": "dono",
    "たん": "tan",
}

# Kinship and address words: romaji (--honorifics keep) or English (english).
# Translation-only models follow glossaries but ignore style notes, so this is
# how they get either choice.
KINSHIP = {
    "お兄ちゃん": ("Onii-chan", "big brother"),
    "お兄さん": ("Onii-san", "big brother"),
    "お兄様": ("Onii-sama", "brother"),
    "お姉ちゃん": ("Onee-chan", "big sis"),
    "お姉さん": ("Onee-san", "big sister"),
    "お姉様": ("Onee-sama", "sister"),
    "兄さん": ("Nii-san", "brother"),
    "姉さん": ("Nee-san", "sister"),
    "先輩": ("Senpai", None),  # no good English word; left to the model
}


def honorific_word(ja: str, hon: str, text: str) -> bool:
    """お姫様: an honorific prefix makes a one-kanji name an ordinary word."""
    if len(ja) != 1:
        return False
    i = text.find(ja + hon)
    return i > 0 and text[i - 1] in "おご御"


def address_pairs(
    name_pairs: dict[str, str], current: str, honorifics: str = "keep"
) -> dict[str, str]:
    """Extra (ja, en) glossary pairs for the address terms in `current`.

    keep:    灯ちゃん → Akari-chan, お兄ちゃん → Onii-chan
    english: 灯ちゃん → Akari,      お兄ちゃん → big brother
    """
    extra: dict[str, str] = {}
    for ja, en in name_pairs.items():
        for hon, rom in HONORIFIC_EN.items():
            if ja + hon in current and not honorific_word(ja, hon, current):
                extra[ja + hon] = f"{en}-{rom}" if honorifics == "keep" else en
    for ja, (romaji, english) in KINSHIP.items():
        if ja in current:
            en = romaji if honorifics == "keep" else english
            if en:
                extra[ja] = en
    return extra


def with_address_pairs(
    name_pairs: list[tuple[str, str]], current: str, honorifics: str = "keep"
) -> list[tuple[str, str]]:
    """Name pairs + address pairs, longest Japanese first (灯ちゃん before 灯)."""
    pairs = dict(name_pairs)
    extra = address_pairs(pairs, current, honorifics)
    merged = {**extra, **{k: v for k, v in pairs.items() if k not in extra}}
    return sorted(merged.items(), key=lambda kv: -len(kv[0]))


# ------------------------------------------------------------ rendering

MAX_PERSONALITY = 6


def render_character(c: Character, show_traits: bool = True) -> str:
    head = f"- {c.name or c.original}"
    tags = []
    if c.gender_label:
        tags.append(c.gender_label)
    if c.role == "main":
        tags.append("protagonist")
    if tags:
        head += f" ({'; '.join(tags)})"

    forms = []
    for t in name_terms(c):
        if t.kind == "alias":
            forms.append(f"{t.ja} (nickname/alias)")
        elif t.kind in ("family", "given"):
            forms.append(f"{t.ja} = {t.en} ({t.kind} name)")
        else:
            forms.append(f"{t.ja} = {t.en}")
    lines = [head]
    if forms:
        lines.append("  Japanese: " + "; ".join(forms))
    latin_aliases = [a for a in c.aliases if not is_japanese(a)]
    if latin_aliases:
        lines.append("  Also known as: " + ", ".join(latin_aliases))
    if show_traits:
        if c.relations:
            lines.append("  Role: " + ", ".join(c.relations))
        if c.personality:
            lines.append("  Personality: " + ", ".join(c.personality[:MAX_PERSONALITY]))
    return "\n".join(lines)


def render_selection(sel: Selection, show_traits: bool = True) -> str:
    if not sel:
        return ""
    parts = []
    if sel.characters:
        parts.append(
            "# Characters in this scene\n"
            "Use these English spellings for names. Gender/pronouns listed here "
            "are authoritative; do not guess them from the name. Names are "
            "family-name first; keep the order the source uses. A listed name "
            "can also be an ordinary word: treat it as a name only when the "
            "source uses it as one.\n"
            + "\n".join(render_character(c, show_traits) for c in sel.characters)
        )
    if sel.custom:
        lines = []
        for ct in sel.custom:
            line = f"- {ct.ja} = {ct.en}"
            if ct.note:
                line += f" ({ct.note})"
            lines.append(line)
        parts.append("# Terminology\nTranslate these terms as specified.\n" + "\n".join(lines))
    return "\n\n".join(parts)
