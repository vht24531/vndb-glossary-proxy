#!/usr/bin/env bash
# A/B test: same lines through vgp (:5678) and straight to LM Studio (:1234).
# Usage (Git Bash):  bash plamo-test.sh            (needs: vgp serve --vn v48121 --format plamo)
# Optional env: PROXY=http://127.0.0.1:5678/v1 DIRECT=http://127.0.0.1:1234/v1 MODEL=plamo-3-translate-8b
PROXY=${PROXY:-http://127.0.0.1:5678/v1}
DIRECT=${DIRECT:-http://127.0.0.1:1234/v1}
MODEL=${MODEL:-plamo-3-translate-8b}
SYS="You are a translator."
STOP='"stop":["<|plamo:tag|>","<|plamo:bos|>"]'

# $1 = url, $2 = messages JSON.
# The body goes through stdin, not the command line: on Windows, Japanese text
# in curl arguments can get mangled. Works with compact (llama.cpp) and
# pretty-printed (LM Studio) JSON. Prints the raw reply if there is no content.
ask() {
  local raw out
  raw=$(printf '%s' "{\"model\":\"$MODEL\",\"temperature\":0,\"max_tokens\":200,$STOP,\"messages\":$2}" |
    curl -sS --max-time 120 "$1/chat/completions" -H "Content-Type: application/json; charset=utf-8" \
      --data-binary @- 2>&1)
  out=$(printf '%s' "$raw" | tr -d '\r' |
    sed -n 's/.*"content": *"\(\([^"\\]\|\\.\)*\)".*/\1/p' | head -1 | sed 's/\\"/"/g; s/\\n/ \/ /g')
  if [ -n "$out" ]; then printf '%s' "$out"; else printf '[no answer] %s' "$(printf '%s' "$raw" | tr -d '\r\n' | cut -c1-300)"; fi
}

run() { # $1 = label, $2 = user/assistant messages (no system)
  local p d
  p=$(ask "$PROXY" "[{\"role\":\"system\",\"content\":\"$SYS\"},$2]")
  d=$(ask "$DIRECT" "[{\"role\":\"system\",\"content\":\"[plamo-translate]\\ntarget_lang=en\"},$2]")
  printf '%s\n  proxy:  %s\n  direct: %s\n' "$1" "$p" "$d"
}
u() { printf '{"role":"user","content":"%s"}' "$1"; }
a() { printf '{"role":"assistant","content":"%s"}' "$1"; }

echo "== Check: proxy $PROXY, LM Studio $DIRECT, model $MODEL"
printf '  proxy status: %s\n' "$(curl -sS --max-time 5 "${PROXY%/v1}/status" 2>&1 | tr -d '\r\n' | cut -c1-200)"
printf '  LM Studio models: %s\n' "$(curl -sS --max-time 5 "$DIRECT/models" 2>&1 | tr -d '\r\n ' | grep -o '"id":"[^"]*"' | tr '\n' ' ')"
echo

echo "== Names (expect Emiru / Akari / Nunose / Kaguya / Hime / Kumatori)"
for l in '笑留「隊長、異常ありません！」' '灯ちゃん、こっちにおいで。' '布忍さんは今日も元気だな。' \
         '輝夜「うるさいわね、あんたには関係ないでしょ」' '姫ちゃん、待って！' '熊取さん、護衛お願いね。'; do
  run "$l" "$(u "$l")"
done

echo; echo "== Names that are also words (expect NO name: light / princess)"
for l in '灯を消して。' 'まるでお姫様みたいだ。'; do run "$l" "$(u "$l")"; done

echo; echo "== Pronouns with no subject, after a context line (expect she / he / she / she)"
run 'Emiru → そう言って、敬礼した。'   "$(u '笑留が部屋に入ってきた。'),$(a 'Emiru entered the room.'),$(u 'そう言って、敬礼した。')"
run 'Seiji → そう言って、微笑んだ。'   "$(u '精治が部屋に入ってきた。'),$(a 'Seiji entered the room.'),$(u 'そう言って、微笑んだ。')"
run 'Iori → 「行くぞ」と立ち上がった。' "$(u '伊織は窓の外を見ていた。'),$(a 'Iori was looking out the window.'),$(u '「行くぞ」と言って、立ち上がった。')"
run 'Kaguya → 怒って出ていった。'      "$(u '輝夜は俺を睨んだ。'),$(a 'Kaguya glared at me.'),$(u '怒って、部屋を出ていった。')"
