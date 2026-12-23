#!/bin/bash
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
base="${STUDIO_HOME:-$HOME/Library/Application Support/DouyinLiveStudio}/sense"
mkdir -p "$base"
url='https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/'
for file in model.int8.onnx tokens.txt; do
  if [ -n "${1:-}" ]; then
    cp "$1/$file" "$base/$file.part"
  else
    curl -fLsS --retry 4 "$url$file" -o "$base/$file.part"
  fi
done
echo 'c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51  '"$base/model.int8.onnx.part" | shasum -a 256 -c -
test "$(git hash-object "$base/tokens.txt.part")" = 2cfc92fc2ff26aaa690b7c01fd96b41109413881
if [ ! -x "$base/env/bin/python" ]; then
  uv venv --python 3.13 "$base/env"
fi
uv pip install --python "$base/env/bin/python" sherpa-onnx==2.0.4 numpy==2.5.5
"$base/env/bin/python" -c 'import sherpa_onnx,numpy'
mv "$base/model.int8.onnx.part" "$base/model.int8.onnx"
mv "$base/tokens.txt.part" "$base/tokens.txt"
touch "$base/ready"
