#!/bin/bash
# AutoDJ を起動する（Finder でダブルクリック）。
# 初回だけ準備（Python のライブラリのインストール。数分）をしてから、ブラウザで画面を開く。
# 終わるときは、このウィンドウで Control + C を押すか、ウィンドウを閉じる。

cd "$(dirname "$0")" || exit 1
PORT="${AUTODJ_PORT:-5050}"
URL="http://localhost:$PORT"

pause() { echo; read -r -p "Enter キーで閉じます" _; }

# ---- Python（3.10 以上）を探す
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  p="$(command -v "$c" 2>/dev/null)" || continue
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$p"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 以上が見つかりません。"
  echo "ターミナルで次を実行してから、もう一度この「起動.command」を開いてください:"
  echo
  echo '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"   # Homebrew（入っていなければ）'
  echo '  brew install python ffmpeg'
  pause; exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "※ ffmpeg がありません。mp3 以外のファイルの読み込みと、mp3 の書き出しには ffmpeg が要ります（brew install ffmpeg）。"
  echo
fi

# ---- 初回（または requirements.txt が変わったとき）だけ準備する
STAMP=".venv/.requirements"
if [ ! -x .venv/bin/python ] || ! cmp -s requirements.txt "$STAMP"; then
  echo "はじめての準備をしています（数分かかります）…"
  [ -x .venv/bin/python ] || "$PY" -m venv .venv || { echo "準備に失敗しました（venv）"; pause; exit 1; }
  .venv/bin/python -m pip install --quiet --upgrade pip
  if ! .venv/bin/python -m pip install --quiet -r requirements.txt; then
    echo "ライブラリのインストールに失敗しました。ネットにつながっているか確認して、もう一度開いてください。"
    pause; exit 1
  fi
  cp requirements.txt "$STAMP"
  echo "準備ができました。"
fi

# ---- すでに動いていれば、画面を開くだけ
if curl -s -o /dev/null "$URL/api/settings"; then
  echo "AutoDJ はもう動いています。ブラウザで開きます: $URL"
  open "$URL"; exit 0
fi

echo "AutoDJ を起動します: $URL"
echo "終わるときは、このウィンドウで Control + C を押すか、ウィンドウを閉じてください。"
( for _ in $(seq 1 60); do
    sleep 0.5
    if curl -s -o /dev/null "$URL/api/settings"; then open "$URL"; exit 0; fi
  done ) &
exec .venv/bin/python -m backend.app --port "$PORT"
