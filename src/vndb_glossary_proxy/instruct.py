"""Prompt formats for instruction-trained translation models.

Hy-MT3 (Tencent, --format hymt) and Index-Translate (bilibili, --format index)
are translation models, not chat models: they have no system prompt and were
trained on one user message in a fixed template. The glossary goes in that
template's terminology slot. Gender and the previous lines go in its
background (Hy-MT3) or notes (Index-Translate) slot. Templates are taken from
the model cards:

- Hy-MT3: huggingface.co/tencent/Hy-MT3-7B, "Terminology" and "Structured
  Data 2" (background information) instructions.
- Index-Translate: github.com/bilibili/Index-Translate docs/prompts.md
  "instTrans" template and inference/llm/translate.py (the training-aligned
  Chinese form, which the authors say gives the highest adherence).

Both work through /v1/chat/completions (LM Studio, llama.cpp, Ollama).
"""

from __future__ import annotations

from .glossary import Glossary, Selection, with_address_pairs
from .plamo import glossary_pairs

FORMATS = ("hymt", "index")

# English / Chinese names for the target language. Hy-MT3 wants the full
# English name in English prompts; Index-Translate's client uses Chinese names.
LANG_EN = {
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "pt": "Portuguese",
    "ru": "Russian",
    "it": "Italian",
    "pl": "Polish",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "th": "Thai",
}
LANG_ZH = {
    "en": "英语",
    "zh": "中文",
    "ja": "日语",
    "ko": "韩语",
    "de": "德语",
    "fr": "法语",
    "es": "西班牙语",
    "pt": "葡萄牙语",
    "ru": "俄语",
    "it": "意大利语",
    "pl": "波兰语",
    "vi": "越南语",
    "id": "印尼语",
    "th": "泰语",
}

GENDER_EN = {"m": "male, he/him", "f": "female, she/her", "o": "non-binary, they/them"}
GENDER_ZH = {"m": "男性，用 he/him", "f": "女性，用 she/her", "o": "非二元性别，用 they/them"}

HISTORY_LINES = 3  # previous source/translation pairs shown as background

INDEX_VOICE_NOTE = (
    "这是视觉小说的台词或旁白，译文要自然，保留每个角色的说话风格与语气（傲娇、粗鲁、礼貌、可爱等）"
)
INDEX_HONORIFIC_NOTES = {
    "keep": "保留日语敬称和称谓的罗马音（-san、-chan、-kun、-sama、senpai、onii-chan），"
    "不要译成 Mr./Ms. 或 big brother",
    "english": "不要保留日语敬称（-san、-chan、-kun 等），称谓译成自然的英语（如 big brother）",
}


def term_pairs(
    glossary: Glossary, sel: Selection, current: str, honorifics: str = "keep"
) -> list[tuple[str, str]]:
    """Glossary pairs for the line: names, name+honorific forms, kinship words."""
    return with_address_pairs(glossary_pairs(glossary, sel, current), current, honorifics)


def people(sel: Selection, gender_map: dict[str, str]) -> list[str]:
    out = []
    for c in sel.characters:
        jp = "".join(c.original.split()) or c.name
        tag = gender_map.get(c.gender or "")
        if c.name and tag:
            out.append(f"{jp} ({c.name}): {tag}")
        elif tag:
            out.append(f"{jp}: {tag}")
    return out


def build_hymt(
    current: str,
    pairs: list[tuple[str, str]],
    characters: list[str],
    history: list[tuple[str, str]],
    target_lang: str = "en",
) -> str:
    lang = LANG_EN.get(target_lang.lower(), target_lang)
    parts = []
    background = []
    if characters:
        background.append("Characters:\n" + "\n".join(f"- {p}" for p in characters))
    if history:
        background.append(
            "Previous lines:\n" + "\n".join(f"{s} → {t}" for s, t in history[-HISTORY_LINES:])
        )
    if background:
        parts.append("[Background Information]\n" + "\n".join(background) + "\n")
    if pairs:
        parts.append(
            "Reference the following translations:\n"
            + "\n".join(f"{ja} translates to {en}" for ja, en in pairs)
        )
    parts.append(
        f"Translate the following text into {lang}. Note that you must ONLY output "
        f"the translated result without any additional explanation:\n{current}"
    )
    return "\n".join(parts)


def build_index(
    current: str,
    pairs: list[tuple[str, str]],
    characters: list[str],
    history: list[tuple[str, str]],
    target_lang: str = "en",
    honorifics: str = "keep",
) -> str:
    lang = LANG_ZH.get(target_lang.lower(), target_lang)
    cons = []
    if pairs:
        cons.append("【硬性要求】专名/术语对照: " + "、".join(f"{ja}→{en}" for ja, en in pairs))
    if characters:
        cons.append("【注意】人物性别：" + "；".join(characters))
    if history:
        prev = " / ".join(f"{s}（{t}）" for s, t in history[-HISTORY_LINES:])
        cons.append(f"【注意】上文：{prev}")
    cons.append(f"【注意】{INDEX_VOICE_NOTE}")
    cons.append(f"【注意】{INDEX_HONORIFIC_NOTES[honorifics]}")
    if not cons:
        return f"请将以下日语文本翻译为{lang}，直接输出翻译结果，不要进行任何解释。\n\n{current}"
    return (
        f"请将以下日语视觉小说台词翻译成{lang}，并且严格遵循所有约束要求。\n\n"
        f"【源文】\n{current}\n\n"
        "【约束要求】\n"
        + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(cons))
        + "\n\n只输出译文，不要有任何额外说明。"
    )


def build_prompt(
    fmt: str,
    glossary: Glossary | None,
    sel: Selection | None,
    current: str,
    history: list[tuple[str, str]],
    target_lang: str = "en",
    traits: bool = True,
    honorifics: str = "keep",
) -> str:
    pairs: list[tuple[str, str]] = []
    chars: list[str] = []
    if glossary is not None and sel is not None:
        pairs = term_pairs(glossary, sel, current, honorifics)
        if traits:
            chars = people(sel, GENDER_ZH if fmt == "index" else GENDER_EN)
    else:
        pairs = with_address_pairs([], current, honorifics)
    if fmt == "hymt":
        return build_hymt(current, pairs, chars, history, target_lang)
    return build_index(current, pairs, chars, history, target_lang, honorifics)
