# vndb-glossary-proxy

An OpenAI-compatible proxy for machine-translating visual novels with an LLM. It sits between your translation frontend (e.g. [LunaTranslator](https://github.com/HIllya51/LunaTranslator)) and any OpenAI-compatible backend (LM Studio, Ollama, llama.cpp, vLLM, OpenRouter, ...). Each request gets a short **character glossary** built from [VNDB](https://vndb.org) data, so the model spells names consistently and uses the right pronouns.

```
LunaTranslator ──► vgp (127.0.0.1:5678) ──► LM Studio / Ollama / any /v1 API
                     │
                     └─ looks at the line, finds which characters are mentioned,
                        adds their names/gender/personality to the system prompt
```

## Why

LLMs are good at Japanese but bad at names. They don't know that さつき is *Satsuki* and not *Satuki*, that 灯ちゃん is a girl named *Akari* and not a lamp, or that the person called 朝倉さん is the same one as さつき. A wrong name or pronoun in every third line ruins a read-through.

What gets sent, and why:

- **Only the characters in the scene.** The proxy scans the current line, the context lines your client sends, and the last few lines it has seen (`--memory`), and includes only the characters mentioned there plus the protagonist. A 40-character cast costs nothing until those characters show up.
- **Every name form the text actually uses.** VNDB stores `朝倉 さつき`. The glossary maps the full name, the family name (朝倉 → Asakura) and the given name (さつき → Satsuki), plus Japanese aliases. One-kanji names like 灯 or 姫 only count when an honorific follows them (灯ちゃん), so 灯を消して ("turn off the light") doesn't pull in Akari.
- **Gender as pronouns** (`female, she/her`), so the model doesn't guess from the name.
- **Personality and relationship traits** for the matched characters only (`Blunt, Short-tempered`, `Older Sister, Aunt`). These help with voice and terms of address. Appearance, school year and sexual traits are dropped as noise.
- **Spoiler-safe by default.** Spoiler-tagged genders, traits and characters stay hidden unless you pass `--spoilers 2`.

Example: for the line `さつき「悟くん、おはよう」` in *Saiminjutsu 3* the glossary is:

```
# Characters in this scene
Use these English spellings for names. Gender/pronouns listed here are authoritative; ...
- Fukamachi Satoru (male, he/him; protagonist)
  Japanese: 深町悟 = Fukamachi Satoru; 深町 = Fukamachi (family name); 悟 = Satoru (given name)
  Role: Nephew
- Asakura Satsuki (female, she/her)
  Japanese: 朝倉さつき = Asakura Satsuki; 朝倉 = Asakura (family name); さつき = Satsuki (given name)
  Role: Class President
```

## Install

Python 3.10+.

```bash
pip install git+https://github.com/vht24531/vndb-glossary-proxy
# or, with uv:
uv tool install git+https://github.com/vht24531/vndb-glossary-proxy
```

This installs the `vgp` command (also available as `vndb-glossary-proxy` and `python -m vndb_glossary_proxy`).

To update later: `uv tool upgrade vndb-glossary-proxy` (or `pip install -U git+https://github.com/vht24531/vndb-glossary-proxy`).

## Usage

Find the VN's id on vndb.org (the `v12345` in the URL), then:

```bash
# LM Studio on the default port
vgp serve --vn v11928

# any other OpenAI-compatible backend
vgp serve --vn v11928 --upstream http://127.0.0.1:11434/v1                      # Ollama
vgp serve --vn v11928 --upstream https://openrouter.ai/api/v1 --api-key sk-... --model some/model
```

The first time a VN is used, its characters are downloaded from VNDB and cached. In LunaTranslator, add an OpenAI-compatible LLM translator with:

| Setting | Value |
|---|---|
| API address | `http://127.0.0.1:5678` |
| API key | anything (vgp uses `--api-key`, or forwards whatever the client sends) |
| Model | whatever your backend expects (or force one with `--model`) |
| Context lines | 3–5 is a good start; the proxy also checks names in these lines |

### Switching VNs without restarting

```bash
curl -X POST http://127.0.0.1:5678/vn -d '{"vndb_id": "v48121"}'
curl -X POST http://127.0.0.1:5678/vn -d '{"vndb_id": null}'     # glossary off
curl http://127.0.0.1:5678/status
```

### Inspecting what gets sent

```bash
vgp show v11928                      # glossary for every character
vgp show v11928 "朝倉さんが来た。"      # only what would be sent for this line
vgp show v11928 "朝倉さんが来た。" --full   # complete system prompt
curl -G http://127.0.0.1:5678/preview --data-urlencode "text=朝倉さん"   # same, from the running proxy
```

`vgp serve --debug` logs every request body. Normal logging shows which characters were added to each request:

```
10:23:04 INFO chat -> qwen3-14b | glossary: Fukamachi Satoru, Segawa Tsubasa
```

### Other commands

```bash
vgp fetch v11928 v48121      # download / refresh VNDB data
vgp list                     # cached VNs
```

## Options

| `serve` flag | Default | |
|---|---|---|
| `--vn` | none | VNDB id to load at startup |
| `--upstream` | `http://127.0.0.1:1234/v1` | backend base URL including `/v1` (env `VGP_UPSTREAM`) |
| `--api-key` | none | bearer key for the backend (env `VGP_API_KEY`). Without it, the client's `Authorization` header is forwarded |
| `--model` | client's | force a model name |
| `--mode` | `replace` | `replace`: use vgp's translation prompt instead of the client's. `append`: keep the client's system prompt and add only the glossary |
| `--format` | `openai` | `openai`: glossary in the system prompt (chat models). `plamo`: PLaMo 3 Translate. `hymt`: Tencent Hy-MT3. `index`: bilibili Index-Translate (see below) |
| `--target-lang` | `en` | target language for the `plamo`/`hymt`/`index` formats |
| `--honorifics` | `keep` | `keep`: -san/-chan and onii-chan/senpai stay in romaji. `english`: natural English instead (灯ちゃん → Akari, お兄ちゃん → big brother). Works in every format, also for `vgp show` |
| `--speaker` | `given` | how speaker names are shown: `given` (Kaori), `source` (as the game writes it), `full` (Fukamachi Kaori), `none` (dialogue only). See below |
| `--reasoning` | `auto` | `off`: ask thinking models (Gemma 4, Qwen, ...) to answer without thinking first. `keep`: pass the client's settings through. `auto`: `off` for local/LAN backends, `keep` for cloud APIs |
| `--fix-pronouns` | off | swap he/she in replies when the line's named characters share one gender (see PLaMo section) |
| `--prompt-file` | built-in | your own base prompt, used in `replace` mode |
| `--memory` | `5` | keep characters mentioned in the last N lines in the glossary (dialogue after a name usually has no name in it) |
| `--spoilers` | `0` | `0` hides spoiler-tagged data, `1` minor spoilers, `2` everything (true genders included) |
| `--no-traits` | off | names and pronouns only, no personality/role hints |
| `--host` / `--port` | `127.0.0.1` / `5678` | listen address |
| `--data-dir` | see below | cache location (env `VGP_DATA_DIR`) |

Cache location: `%LOCALAPPDATA%\vndb-glossary-proxy` on Windows, `~/Library/Application Support/vndb-glossary-proxy` on macOS, `~/.local/share/vndb-glossary-proxy` on Linux.

## PLaMo 3 Translate (`--format plamo`)

[PLaMo 3 Translate](https://huggingface.co/pfnet/plamo-3-translate-8b-GGUF) is a translation-only model: it doesn't follow instructions and has its own prompt format (PFML3) with built-in **glossary** and **context** fields. With `--format plamo` the proxy builds that prompt itself instead of a system prompt:

- matched name forms go into PLaMo's glossary (`灯 → Akari`, `布忍 → Nunose`, ...). One-kanji forms are only added when the line uses them as a name, so 灯を消して is still "turn off the light";
- your client's context lines become PLaMo's translation history;
- a short `登場人物：熊取笑留（女性、彼女）` note goes into the context field;
- the client's system prompt is ignored (PLaMo can't use it), and PLaMo's stop tokens are added.

```bash
vgp serve --vn v48121 --format plamo          # LM Studio with PLaMo loaded
vgp show v48121 "灯ちゃん、こっちにおいで。" --format plamo   # see the PFML3 prompt
```

Tested with PLaMo 3 Translate 2B (llama.cpp) and 8B (LM Studio): the glossary fixed misread names (8B direct: 笑留 "Warau", 灯ちゃん "Tomo-chan", 布忍さん "Bushin"; through the proxy: Emiru, Akari-chan, Nunose-san) and left ordinary words alone (灯を消して is still "turn off the light"). Use `--target-lang` for languages other than English.

### Pronouns: `--fix-pronouns`

Japanese drops subjects, and PLaMo then guesses "he". It ignores gender hints in its context and glossary fields (tested on 2B and 8B), so the proxy fixes the reply instead:

```bash
vgp serve --vn v48121 --format plamo --fix-pronouns
```

Before calling the model, the proxy looks at the current line and the 2 previous source lines. If the only characters named there share one gender, and nobody else is mentioned (父, 店員, 男, ...), and the current line has no explicit 彼/彼女, it swaps wrong-gender English pronouns in the reply (he/him/his/himself ↔ she/her/herself). Otherwise the reply is untouched. It also leaves replies alone that already mention both a he and a she.

| Context → line | PLaMo | with `--fix-pronouns` |
|---|---|---|
| 笑留が部屋に入ってきた。→ そう言って、敬礼した。 | he saluted | **she** saluted |
| 伊織は窓の外を見ていた。→ 「行くぞ」と言って、立ち上がった。 | he said | **she** said |
| 精治が部屋に入ってきた。→ そう言って、微笑んだ。 | he smiled | he smiled |
| 笑留と精治が話している。→ そう言って、笑った。 | (two people: not touched) | |

Limits: it can be wrong when the subject is someone unnamed it can't see (e.g. a male narrator described in third person right after a female character is named). With this flag on, streamed replies arrive in one piece instead of word by word (a one-line PLaMo reply takes ~0.5 s, so in practice you won't notice). Works with `--format openai` too.

## Hy-MT3 and Index-Translate (`--format hymt`, `--format index`)

[Hy-MT3](https://huggingface.co/tencent/Hy-MT3-7B) (Tencent) and [Index-Translate](https://huggingface.co/IndexTeam/Index-Translate-9B) (bilibili) are translation models with no system prompt. They were trained on one user message in a fixed template, which has slots for terminology and background. The proxy fills those slots, using the templates from the model cards:

- **Terminology:** matched names, plus name + honorific (`灯ちゃん → Akari-chan`) and kinship words in the line (`お兄ちゃん → Onii-chan`). Without these entries both models drop the honorific or write "big brother".
- **Background:** the gender of each character named in the line or the previous lines, and the client's last 3 context lines.
- **Index-Translate only:** two style notes (keep each character's voice; keep honorifics in romaji) and `enable_thinking: false`.

```bash
vgp serve --vn v48121 --format hymt     # LM Studio with Hy-MT3-7B loaded
vgp serve --vn v48121 --format index    # LM Studio with Index-Translate-9B loaded
vgp show v48121 "灯ちゃん、こっちにおいで。" --format index   # see the prompt
```

Tested with the small versions (Hy-MT3-1.8B, Index-Translate-2B, Q4_K_M, llama.cpp) on the 20-line `vn-test.sh` set. Both got every name right, kept "light" and "princess" as words, and produced Onii-chan and Senpai. Both also got all three subject-less pronoun lines right (Emiru → she, Iori → she, Seiji → he) without `--fix-pronouns`. Only characters named in the lines are listed: when the protagonist (male) was always included, the 1.8B model wrote "he" for Emiru and Iori.

## Comparing models

`scripts/vn-test.sh` sends 25 fixed lines through the running proxy and prints each answer with its time. The lines cover names, words that look like names, subject-less pronouns, character voices, SFX and five explicit adult lines (answers that look like refusals are marked `[REFUSED?]`). Run it once per model:

```bash
vgp serve --vn v48121 --format plamo --fix-pronouns --memory 0    # PLaMo loaded in LM Studio
bash scripts/vn-test.sh
vgp serve --vn v48121 --memory 0                                  # a chat model (Gemma, ...)
bash scripts/vn-test.sh
```

`--memory 0` stops characters from one test line leaking into the next. If several models are loaded, choose one with `MODEL=<id> bash scripts/vn-test.sh`.

## Recommended setup (same for every game)

**LunaTranslator**
- Select every hook that carries text, including a separate name hook (【深町 かおり】) if the game has one. The order doesn't matter.
- Text processing: leave everything at default. **Filter Line Breaks on or off gives the same result**, because the proxy removes the layout itself.
- Translator: custom OpenAI-compatible API, base `http://127.0.0.1:5678/v1`, any model name, 2 context lines, streaming on. Leave the prompt fields empty (the proxy writes the prompt).

**Proxy**
```shell
vgp serve --vn <vndb id>                               # Gemma 4 / any chat model
vgp serve --vn <vndb id> --format plamo --fix-pronouns # PLaMo 3 Translate
```
Optional: `--speaker given|source|full|none`, `--honorifics keep|english`.

## Follow the game automatically (LunaTranslator)

LunaTranslator's game library keeps a VNDB id per game (Game Management → game → Metadata → vndb). Luna can send it with every translation request, and the proxy then switches to that VN by itself, so you don't need `--vn` or a restart when you change games.

In Luna, open your OpenAI-compatible translator's settings → **Other Parameters** → add one row:

| Key | Value | Type |
|---|---|---|
| `vndb_id` | `__import__('myutils.config').config.savehook_new_data.get(__import__('gobject').base.gameuid,{}).get('vid',0)` | json/python |

Luna evaluates the value for each request: it is the VNDB id of the game Luna is attached to, or 0 when the game has no id or no game is attached. The proxy then:
- loads that VN the first time it sees a new id (fetched from VNDB once, then cached), and logs `Client switched game: v48121 -> v11928`
- keeps the current VN on 0, so `--vn` still works as a fallback
- removes `vndb_id` before forwarding, so the model never sees it
- keeps the current VN if a VN can't be loaded (e.g. offline) and retries after 5 minutes

Start the proxy once, without `--vn`, for example from a shortcut in your Windows Startup folder (`Win+R` → `shell:startup`) with the target `vgp serve` (add `--format plamo --fix-pronouns` for PLaMo).

## Speaker names (`--speaker`)

The proxy finds the speaker itself and writes the name in front of the translation, so every model and every line shows it the same way. It recognises:

- one line: `深町かおり「…」`
- a separate name hook, before or after the text (Luna joins hooks with a line break): `「…」` + `【深町 かおり】`
- dialogue the game breaks over several lines: `「うん。…って` + `思っていたの」` + `【深町 かおり】`
- any of these joined by spaces instead of line breaks (Luna's Filter Line Breaks)

Line breaks inside a message are treated as layout and joined, and so are the spaces Filter Line Breaks puts between Japanese text, so each game and Luna setting sends the same text to the model.

Only the dialogue goes to the model, with a note saying who speaks, so it still gets the voice and pronouns right. Then the proxy adds the label:

| `--speaker` | 【深町 かおり】「…」 |
|---|---|
| `given` (default) | Kaori: "…" |
| `source` | Fukamachi Kaori: "…" (as the game writes it; 【かおり】 gives Kaori) |
| `full` | Fukamachi Kaori: "…" |
| `none` | "…" (use when the game already shows its name box) |

A name counts when it is in brackets (【…】, 〔…〕, […]) or is exactly a character name from VNDB. 【？？？】 becomes `???:`. Names that aren't in VNDB (店員, クラスメイト) are left to the model, which translates them. Narration such as そう言って「はい」と答えた。 is never treated as a speaker line. With `--speaker` active, streamed replies arrive in one piece (a line takes well under a second).

## Custom terms

VNDB only knows characters. For places, organizations, made-up words, or to override a name, create `<data-dir>/v12345.terms.txt`:

```
# JAPANESE = ENGLISH  # optional note
夜鷹 = Yotaka  # the night express train
魔術師 = magus
```

Terms are added to the prompt only when they appear in the text, the same way characters are.

## Endpoints

| | |
|---|---|
| `POST /v1/chat/completions` | system prompt rewritten, everything else (streaming included) passed through |
| `* /v1/*` | passed through unchanged (`/v1/models`, ...) |
| `GET /status` | active VN, upstream, request counters |
| `POST /vn` | `{"vndb_id": "v123", "refresh": false}` switch VN; `null` turns the glossary off |
| `GET /preview?text=...` | system prompt that would be sent for `text` |

## Development

```bash
git clone https://github.com/vht24531/vndb-glossary-proxy && cd vndb-glossary-proxy
uv venv && uv pip install -e '.[dev]'
pytest && ruff check .
```

The tests run offline against recorded VNDB responses in `tests/fixtures/` and a fake upstream server.

## License

MIT. Character data comes from [VNDB](https://vndb.org) under its [data license](https://vndb.org/d17#4).
