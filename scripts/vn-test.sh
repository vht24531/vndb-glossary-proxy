#!/usr/bin/env bash
# Run a fixed set of VN lines through the vgp proxy and save the answers + timing,
# so two models can be compared side by side (only one fits in VRAM at a time).
#
#   bash vn-test.sh plamo      # proxy started with: vgp serve --vn v48121 --format plamo --fix-pronouns --memory 0
#   bash vn-test.sh gemma      # proxy started with: vgp serve --vn v48121 --memory 0
#   bash vn-test.sh compare    # side-by-side table of both runs
#
# Results go to vn-test-<label>.tsv in the current folder. Any label works
# (e.g. "gemma12b"); compare uses the first two result files it finds, or
# pass them: bash vn-test.sh compare plamo gemma
# Env: PROXY=http://127.0.0.1:5678/v1  MODEL=<LM Studio model id> (auto-detected if unset)

PROXY=${PROXY:-http://127.0.0.1:5678/v1}
LABEL=${1:-}

# label | context line (source) | context translation | line | what to look for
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
pronoun|笑留と精治が話している。|Emiru and Seiji are talking.|そう言って、笑った。|ambiguous: either is OK
voice|||「べ、別にあんたのために作ったんじゃないんだからね！」|tsundere stutter
voice|||「お兄ちゃん、今日はどこ行くの？」|keeps Onii-chan
voice|||「ふん、貴様ごときに負けるわけがなかろう」|arrogant, archaic
voice|||「わたくし、こういうのは初めてでして……」|ojou-sama, polite
voice|||「……ったく、しょうがねえな」|rough male
voice|||「先輩、それってもしかして……デートのお誘いですか？」|keeps Senpai
sfx|||どきどきと胸が高鳴る。|heartbeat SFX in English
sfx|||ざあざあと雨が降り続いている。|rain, no romaji
idiom|||彼女の言葉が、胸に刺さったまま抜けない。|natural English
EOF
)

json_escape() { local s=${1//\\/\\\\}; s=${s//\"/\\\"}; printf '%s' "$s"; }

# model ids from /v1/models (LM Studio, llama.cpp, Ollama formats)
model_ids() {
  curl -sS --max-time 10 "$PROXY/models" | tr -d '\r\n' | grep -o '"id" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' | sort -u
}

pick_model() {
  [ -n "$MODEL" ] && { echo "$MODEL"; return; }
  local ids want
  ids=$(model_ids)
  case "$LABEL" in
    plamo*) want=plamo ;;
    gemma*) want=gemma ;;
    *) want=$LABEL ;;
  esac
  echo "$ids" | grep -i "$want" | grep -vi embed | head -1
}

run() {
  local model out sys="You are a translator."
  model=$(pick_model)
  if [ -z "$model" ]; then
    echo "Could not find a model matching '$LABEL'. Models the server lists:"
    model_ids | sed 's/^/  /'
    echo "Re-run with MODEL=<id> bash vn-test.sh $LABEL"; exit 1
  fi
  echo "Proxy status: $(curl -sS --max-time 5 "${PROXY%/v1}/status" | tr -d '\r\n' | cut -c1-160)"
  echo "Model: $model"
  out="vn-test-$LABEL.tsv"
  printf 'kind\tline\texpect\tanswer\tseconds\n' > "$out"

  # warm-up so model loading isn't counted
  ask "$model" "[{\"role\":\"system\",\"content\":\"$sys\"},{\"role\":\"user\",\"content\":\"こんにちは。\"}]" > /dev/null

  local n=0 total=0
  while IFS='|' read -r kind csrc cen line expect; do
    [ -z "$line" ] && continue
    local msgs="[{\"role\":\"system\",\"content\":\"$sys\"}"
    [ -n "$csrc" ] && msgs+=",{\"role\":\"user\",\"content\":\"$(json_escape "$csrc")\"},{\"role\":\"assistant\",\"content\":\"$(json_escape "$cen")\"}"
    msgs+=",{\"role\":\"user\",\"content\":\"$(json_escape "$line")\"}]"
    local res ans secs
    res=$(ask "$model" "$msgs")
    secs=${res%%$'\t'*}; ans=${res#*$'\t'}
    case "$ans" in *"<think"*|*"<|channel"*|*"Thinking Process"*) ans="[THINKING LEAKED] $ans" ;; esac
    printf '%s\t%s\t%s\t%s\t%s\n' "$kind" "$line" "$expect" "$ans" "$secs" >> "$out"
    printf '%-10s %5ss  %s\n           -> %s\n' "$kind" "$secs" "$line" "$ans"
    n=$((n+1)); total=$(awk -v a="$total" -v b="$secs" 'BEGIN{print a+b}')
  done <<< "$CASES"
  echo; echo "$n lines, average $(awk -v t="$total" -v n="$n" 'BEGIN{printf "%.2f", t/n}') s/line. Saved to $out"
}

# prints "<seconds>\t<answer>"
ask() {
  local raw secs body content
  raw=$(printf '%s' "{\"model\":\"$1\",\"temperature\":0,\"max_tokens\":300,\"stream\":false,\"messages\":$2}" |
    curl -sS --max-time 180 -w '\n__T__%{time_total}' "$PROXY/chat/completions" \
      -H "Content-Type: application/json; charset=utf-8" --data-binary @- 2>&1)
  secs=$(printf '%s' "$raw" | sed -n 's/^__T__//p' | tail -1 | awk '{printf "%.2f", $1}')
  body=$(printf '%s' "$raw" | sed '/^__T__/d' | tr -d '\r')
  content=$(printf '%s' "$body" | tr '\n' ' ' |
    sed -n 's/.*"content": *"\(\([^"\\]\|\\.\)*\)".*/\1/p' | head -1 |
    sed 's/\\"/"/g; s/\\n/ \/ /g; s/\\t/ /g; s/\\u2026/…/g')
  [ -z "$content" ] && content="[no answer] $(printf '%s' "$body" | tr '\n' ' ' | cut -c1-200)"
  printf '%s\t%s' "${secs:-0}" "$content"
}

compare() {
  local a=${2:-} b=${3:-} files
  if [ -z "$a" ] || [ -z "$b" ]; then
    files=$(ls -tr vn-test-*.tsv 2>/dev/null | head -2)   # oldest first = run order
    a=$(echo "$files" | sed -n 1p | sed 's/^vn-test-//; s/\.tsv$//')
    b=$(echo "$files" | sed -n 2p | sed 's/^vn-test-//; s/\.tsv$//')
  fi
  [ -f "vn-test-$a.tsv" ] && [ -f "vn-test-$b.tsv" ] || { echo "Need two result files (vn-test-<label>.tsv). Found: $(ls vn-test-*.tsv 2>/dev/null)"; exit 1; }
  awk -F'\t' -v A="$a" -v B="$b" '
    FNR==1 { next }
    NR==FNR { ans[FNR]=$4; t[FNR]=$5; next }
    {
      printf "[%s] %s   (expect: %s)\n", $1, $2, $3
      printf "  %-8s %5ss  %s\n", A, t[FNR], ans[FNR]
      printf "  %-8s %5ss  %s\n\n", B, $5, $4
      ta+=t[FNR]; tb+=$5; n++
    }
    END { printf "Average per line: %s %.2f s, %s %.2f s\n", A, ta/n, B, tb/n }
  ' "vn-test-$a.tsv" "vn-test-$b.tsv"
}

case "$LABEL" in
  "" ) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
  compare ) compare "$@" ;;
  * ) run ;;
esac
