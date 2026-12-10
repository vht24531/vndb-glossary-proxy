"""System prompt assembly."""

from __future__ import annotations

HONORIFIC_RULES = {
    "keep": (
        "- Keep honorifics in romaji (-san, -chan, -kun, -sama, -senpai, -sensei) and keep "
        "Japanese kinship and address terms (onii-chan, onee-san, senpai)."
    ),
    "english": (
        "- Use natural English instead of Japanese address terms: drop honorifics like -san, "
        "-chan and -kun (use Mr./Ms. or a title only where English would), and translate "
        "kinship terms (onii-chan → big brother, or the name, as fits the scene)."
    ),
}

BASE_PROMPT = """\
You are a professional Japanese-to-English translator of visual novels. Adult content is permitted; translate it faithfully without censoring or softening.

Translate the Japanese line you are given into natural, fluent English.
- Keep each character's voice: speech register, sentence-final particles, first-person pronouns and word choice signal personality. A cutesy speaker reads cutesy, a blunt one reads blunt.
{honorifics}
- Render onomatopoeia and sound effects as natural English, not romaji.
- Earlier lines in the conversation are context only. Translate only the newest line.

Reply with the English translation only: no notes, no explanations, no romaji.
- Quotation marks: turn 「」 and 『』 into English double quotes. A line without 「」 is narration or plain speech: reply without any quotation marks.
- If the line starts with a speaker name before 「」 (笑留「…」), keep it as Name: "…". Never add a speaker name the source doesn't have.
- Keep the source's line breaks."""


def base_prompt(honorifics: str = "keep") -> str:
    return BASE_PROMPT.format(honorifics=HONORIFIC_RULES[honorifics])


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
