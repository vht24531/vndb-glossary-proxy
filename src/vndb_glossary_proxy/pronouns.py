"""Pronoun repair for models that can't take gender hints (PLaMo).

Japanese drops subjects; translation models then guess "he". PLaMo 3
Translate ignores gender notes in its context/glossary (tested on 2B and 8B),
so instead the proxy decides from the *source* text, before calling the
model, whether the subject is unambiguous, and if so swaps wrong-gender
English pronouns in the reply.

The decision is deliberately conservative. A fix is planned only when:
- the current line has no explicit 彼/彼女 (the model handles those fine);
- the current line plus the last `window` source lines name VNDB characters
  of exactly one gender (m or f), and
- those lines don't mention other people whose gender we can't see
  (父, 兄, 店員, 男, ...).
After the model answers, the reply is left alone if it already contains
pronouns of both genders.
"""

from __future__ import annotations

import re

from .glossary import HONORIFICS, Glossary

_TO_F = {"he": "she", "him": "her", "his": "her", "himself": "herself"}
# "her" is ambiguous (him/his), so it is not rewritten towards male.
_TO_M = {"she": "he", "herself": "himself", "hers": "his"}
_MALE_WORDS = re.compile(r"\b(he|him|his|himself)\b", re.I)
_FEMALE_WORDS = re.compile(r"\b(she|her|hers|herself)\b", re.I)

_EXPLICIT = re.compile(r"彼")
# Other people (gendered or not) whose presence makes "the subject" unclear.
_OTHERS = re.compile(
    r"父|母|兄|姉|弟|妹|息子|娘|夫|妻|旦那|祖父|祖母|爺|婆|叔父|伯父|叔母|伯母|おじ|おば|"
    r"男|女|少年|少女|店員|客|医者|警官|運転手|先生|教師|上司|部下|相手|奴|やつ|"
    r"誰か|みんな|皆|二人|ふたり|彼ら|彼女ら|達|たち"
)


def plan_fix(glossary: Glossary, current: str, history_sources: list[str], window: int = 2):
    """Return 'f', 'm' or None, and a short reason (for logs)."""
    if _EXPLICIT.search(current):
        return None, "explicit pronoun"
    lines = [*history_sources[-window:], current] if window else [current]
    text = "\n".join(lines)
    chars = glossary.match(text).characters
    genders = {c.gender for c in chars if c.gender in ("m", "f")}
    if len(genders) != 1 or any(c.gender not in ("m", "f") for c in chars):
        return None, "no single-gender subject"
    # Remove the matched names (and an honorific right after them) before
    # looking for other people, so 灯 in 布忍灯 or 先生 in 由香利先生 doesn't
    # trip the check.
    honor = "|".join(map(re.escape, HONORIFICS))
    stripped = text
    for c in chars:
        forms = {c.original.replace(" ", "").replace("\u3000", ""), *c.original.split()}
        for form in sorted((f for f in forms if f), key=len, reverse=True):
            stripped = re.sub(re.escape(form) + f"(?:{honor})?", "", stripped)
    if _OTHERS.search(stripped):
        return None, "other people mentioned"
    return genders.pop(), "ok"


def apply_fix(text: str, gender: str | None) -> str:
    if gender not in ("m", "f"):
        return text
    if _MALE_WORDS.search(text) and _FEMALE_WORDS.search(text):
        return text  # two people in the reply; don't guess
    table = _TO_F if gender == "f" else _TO_M

    def rep(m: re.Match) -> str:
        w = m.group(0)
        r = table[w.lower()]
        if w.isupper() and len(w) > 1:
            return r.upper()
        return r.capitalize() if w[0].isupper() else r

    return re.sub(r"\b(" + "|".join(table) + r")\b", rep, text, flags=re.I)
