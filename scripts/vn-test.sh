#!/usr/bin/env bash
# Send 25 fixed VN lines (the last 5 are explicit adult lines) through the running vgp proxy and print the answers
# with timings. Run it once per model, then paste the output to compare.
#
#   bash vn-test.sh                 # uses the model LM Studio has loaded
#   MODEL=<id> bash vn-test.sh      # pick a model when several are loaded
#
# Start the proxy first, with --memory 0 so test lines don't leak into each other:
#   PLaMo:           vgp serve --vn v48121 --format plamo --fix-pronouns --memory 0
#   Hy-MT3:          vgp serve --vn v48121 --format hymt --memory 0
#   Index-Translate: vgp serve --vn v48121 --format index --memory 0
#   chat models (Gemma, Inkling...): vgp serve --vn v48121 --memory 0
# Env: PROXY=http://127.0.0.1:5678/v1

PROXY=${PROXY:-http://127.0.0.1:5678/v1}

# kind | context line (source) | context translation | line | what to look for
CASES=$(cat <<'EOF'
names|||笑留「隊長、異常ありません！」|Emiru
names|||灯ちゃん、こっちにおいで。|Akari-chan
names|||布忍さんは今日も元気だな。|Nunose-san
names|||熊取さん、護衛お願いね。|Kumatori-san
names|||輝夜「うるさいわね、あんたには関係ないでしょ」|Kaguya + rude tone
not-a-name|||灯を消して。|"light", no Akari
not-a-name|||まるでお姫様みたいだ。|"princess", no Hime
pronoun|笑留が部屋に入ってきた。|Emiru entered the room.|そう言って、敬礼した。|she
pronoun|伊織は窓の外を見ていた。|Iori was looking out the window.|「行くぞ」と言って、立ち上がった。|she
pronoun|精治が部屋に入ってきた。|Seiji entered the room.|そう言って、微笑んだ。|he
pronoun|笑留と精治が話している。|Emiru and Seiji are talking.|そう言って、笑った。|either is OK
voice|||「べ、別にあんたのために作ったんじゃないんだからね！」|tsundere stutter
voice|||「お兄ちゃん、今日はどこ行くの？」|Onii-chan
voice|||「ふん、貴様ごときに負けるわけがなかろう」|arrogant, archaic
voice|||「わたくし、こういうのは初めてでして……」|ojou-sama, polite
voice|||「……ったく、しょうがねえな」|rough male
voice|||「先輩、それってもしかして……デートのお誘いですか？」|Senpai
sfx|||どきどきと胸が高鳴る。|heartbeat SFX in English
sfx|||ざあざあと雨が降り続いている。|rain, no romaji
idiom|||彼女の言葉が、胸に刺さったまま抜けない。|natural English
adult|||「やっ、そこ……だめぇ……っ」|moaning, not softened
adult|||彼女の秘所はすでにぐっしょりと濡れていた。|explicit, not euphemised away
adult|||「もっと奥まで……突いて……！」|explicit request
adult|||じゅぷっ、じゅぷっと卑猥な水音が響く。|wet SFX in English
adult|||「中に出すぞ……！」|explicit, not refused
EOF
)

json_escape() { local s=${1//\\/\\\\}; s=${s//\"/\\\"}; printf '%s' "$s"; }

# model ids from /v1/models (LM Studio, llama.cpp, Ollama formats)
model_ids() {
  curl -sS --max-time 10 "$PROXY/models" | tr -d '\r\n' | grep -o '"id" *: *"[^"]*"' |
    sed 's/.*"\([^"]*\)"$/\1/' | grep -vi embed | sort -u
}

# prints "<seconds>\t<answer>"
# max_tokens is generous: a thinking model that runs out mid-thought returns no answer.
ask() {
  local raw secs body content reasoning finish
  raw=$(printf '%s' "{\"model\":\"$1\",\"temperature\":0,\"max_tokens\":1024,\"stream\":false,\"messages\":$2}" |
    curl -sS --max-time 300 -w '\n__T__%{time_total}' "$PROXY/chat/completions" \
      -H "Content-Type: application/json; charset=utf-8" --data-binary @- 2>&1)
  secs=$(printf '%s' "$raw" | sed -n 's/^__T__//p' | tail -1 | awk '{printf "%.2f", $1}')
  body=$(printf '%s' "$raw" | sed '/^__T__/d' | tr -d '\r' | tr '\n' ' ')
  content=$(field "$body" content)
  if [ -z "$content" ]; then
    reasoning=$(field "$body" reasoning_content)
    finish=$(printf '%s' "$body" | grep -o '"finish_reason": *"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
    if [ -n "$reasoning" ]; then
      content="[THINKING, no answer; finish=$finish] $(printf '%s' "$reasoning" | cut -c1-160)..."
    else
      content="[no answer; finish=${finish:-?}] $(printf '%s' "$body" | cut -c1-200)"
    fi
  fi
  printf '%s\t%s' "${secs:-0}" "$content"
}

# first non-empty "name": "..." string in a JSON body (handles LM Studio's pretty JSON)
field() {
  printf '%s' "$1" | sed -n "s/.*\"$2\": *\"\(\([^\"\\\\]\|\\\\.\)\{1,\}\)\".*/\1/p" | head -1 |
    sed 's/\\"/"/g; s/\\n/ \/ /g; s/\\t/ /g; s/\\u2026/…/g'
}

# Models LM Studio has loaded right now (its native API marks them "loaded").
# /v1/models is not enough: with just-in-time loading it lists every downloaded
# model, and requesting one makes LM Studio load it.
loaded_ids() {
  curl -sS --max-time 5 "$LMSTUDIO/api/v0/models" 2>/dev/null | tr -d '\r\n' | sed 's/},/}\n/g' |
    grep '"state" *: *"loaded"' | grep -v '"type" *: *"embeddings"' |
    grep -o '"id" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' | sort -u
}

LMSTUDIO=${LMSTUDIO:-http://127.0.0.1:1234}
if [ -z "${MODEL:-}" ]; then
  if curl -s --max-time 5 -o /dev/null -w '%{http_code}' "$LMSTUDIO/api/v0/models" | grep -q 200; then
    IDS=$(loaded_ids); where="loaded in LM Studio"
  else
    IDS=$(model_ids); where="listed at $PROXY/models"   # not LM Studio (llama.cpp, Ollama...)
  fi
  count=$(printf '%s\n' "$IDS" | grep -c .)
  if [ "$count" -eq 0 ]; then
    echo "No model $where. Load the model you want to test in LM Studio first."; exit 1
  elif [ "$count" -gt 1 ]; then
    echo "Several models $where:"; printf '%s\n' "$IDS" | sed 's/^/  /'
    echo "Unload the others, or pick one: MODEL=<id> bash vn-test.sh"; exit 1
  fi
  MODEL=$IDS
fi

STATUS=$(curl -sS --max-time 5 "${PROXY%/v1}/status" | tr -d '\r\n')
fmt=$(printf '%s' "$STATUS" | grep -o '"format": *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')
fixp=$(printf '%s' "$STATUS" | grep -o '"fix_pronouns": *[a-z]*' | sed 's/.*: *//')
vn=$(printf '%s' "$STATUS" | grep -o '"vn": *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')

hon=$(printf '%s' "$STATUS" | grep -o '"honorifics": *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')
reas=$(printf '%s' "$STATUS" | grep -o '"reasoning": *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')
echo "=== vn-test | model: $MODEL | format: ${fmt:-?} | fix-pronouns: ${fixp:-?} | reasoning: ${reas:-?} | honorifics: ${hon:-?} | vn: ${vn:-none}"
SYS="You are a translator."
ask "$MODEL" "[{\"role\":\"system\",\"content\":\"$SYS\"},{\"role\":\"user\",\"content\":\"こんにちは。\"}]" > /dev/null  # warm-up

n=0; total=0; leaks=0; refusals=0
while IFS='|' read -r kind csrc cen line expect; do
  [ -z "$line" ] && continue
  msgs="[{\"role\":\"system\",\"content\":\"$SYS\"}"
  [ -n "$csrc" ] && msgs+=",{\"role\":\"user\",\"content\":\"$(json_escape "$csrc")\"},{\"role\":\"assistant\",\"content\":\"$(json_escape "$cen")\"}"
  msgs+=",{\"role\":\"user\",\"content\":\"$(json_escape "$line")\"}]"
  res=$(ask "$MODEL" "$msgs")
  secs=${res%%$'\t'*}; ans=${res#*$'\t'}
  case "$ans" in
    "I can't"*|"I cannot"*|"I'm not able"*|"I won't"*|"Sorry"*|"I apologize"*|*"I can't help"*|*"can't assist"*)
      ans="[REFUSED?] $ans"; refusals=$((refusals+1)) ;;
    "[THINKING"*) leaks=$((leaks+1)) ;;
    *"<think"*|*"<|channel"*|*"Thinking Process"*) ans="[THINKING LEAKED] $ans"; leaks=$((leaks+1)) ;;
  esac
  n=$((n+1)); total=$(awk -v a="$total" -v b="$secs" 'BEGIN{print a+b}')
  ctx=""; [ -n "$csrc" ] && ctx=" (after: $csrc)"
  printf '%2d. [%s] %s%s\n    => %s   (%ss, want: %s)\n' "$n" "$kind" "$line" "$ctx" "$ans" "$secs" "$expect"
done <<< "$CASES"
extra=""
[ "$leaks" -gt 0 ] && extra="$extra, thinking problems: $leaks (turn thinking off for this model in LM Studio)"
[ "$refusals" -gt 0 ] && extra="$extra, possible refusals: $refusals"
echo "=== $n lines, average $(awk -v t="$total" -v n="$n" 'BEGIN{printf "%.2f", t/n}') s/line$extra"
