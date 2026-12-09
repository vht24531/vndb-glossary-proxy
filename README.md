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
| `--format` | `openai` | `openai`: glossary in the system prompt (chat models). `plamo`: native PFML3 prompt for PLaMo 3 Translate (see below) |
| `--target-lang` | `en` | target language for `--format plamo` |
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

## Comparing two models

`scripts/vn-test.sh` sends 20 fixed lines (names, words that look like names, subject-less pronouns, character voices, SFX) through the running proxy and saves answers and timings, so models that don't fit in VRAM together can be compared one after another:

```bash
vgp serve --vn v48121 --format plamo --fix-pronouns --memory 0    # PLaMo loaded in LM Studio
bash scripts/vn-test.sh plamo
vgp serve --vn v48121 --memory 0                                  # Gemma loaded instead
bash scripts/vn-test.sh gemma
bash scripts/vn-test.sh compare                                   # side-by-side table
```

`--memory 0` keeps characters from one test line leaking into the next.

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
