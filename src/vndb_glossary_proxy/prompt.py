"""System prompt assembly."""

from __future__ import annotations

BASE_PROMPT = """\
You are a professional Japanese-to-English translator of visual novels. Adult content is permitted; translate it faithfully without censoring or softening.

Translate the Japanese line you are given into natural, fluent English.
- Keep each character's voice: speech register, sentence-final particles, first-person pronouns and word choice signal personality. A cutesy speaker reads cutesy, a blunt one reads blunt.
- Keep honorifics in romaji (-san, -chan, -kun, -sama, -senpai, -sensei). Keep kinship and address terms like onii-chan when English has no natural equivalent.
- Render onomatopoeia and sound effects as natural English, not romaji.
- Earlier lines in the conversation are context only. Translate only the newest line.

Reply with the English translation only: no notes, no romaji, no speaker labels. Keep the source's line breaks. Use quotation marks only where the source has 「」 or 『』; never add them otherwise."""


def build_system_prompt(
    base: str, glossary_block: str, client_system: str | None = None, mode: str = "replace"
) -> str:
    """Combine the pieces.

    mode="replace": our base prompt replaces the client's system prompt.
    mode="append":  keep the client's system prompt and append the glossary.
    """
    head = base
    if mode == "append" and client_system:
        head = client_system
    parts = [head.strip()]
    if glossary_block:
        parts.append(glossary_block.strip())
    return "\n\n".join(parts)
