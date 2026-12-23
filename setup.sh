#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
base="${STUDIO_HOME:-$HOME/Library/Application Support/DouyinLiveStudio}"
mkdir -p "$base/vendor"
rec="${RECORDER:-$PWD/../outputs/DouyinLiveRecorder}"
sau="${SAU:-$PWD/../social-auto-upload}"
if [ ! -f "$rec/main.py" ]; then rec="$base/vendor/recorder"; fi
if [ ! -f "$sau/sau_cli.py" ]; then sau="$base/vendor/uploader"; fi
install_dep() {
  if [ ! -d "$2/.git" ]; then
    git clone --no-checkout "https://github.com/$1.git" "$2"
    git -C "$2" checkout --detach "$3"
  fi
  test "$(git -C "$2" rev-parse HEAD)" = "$3" || { echo "请确认已有版本 $2"; exit 1; }
}
if [ ! -e "$rec" ]; then fresh=1; else fresh=0; fi
install_dep ihmily/DouyinLiveRecorder "$rec" add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a
install_dep dreammis/social-auto-upload "$sau" ea113097bd14956975129f0008ecccd221d02218
if [ ! -x "$rec/.venv/bin/python" ]; then
  uv venv --python 3.12 "$rec/.venv"
  uv pip install --python "$rec/.venv/bin/python" -r "$rec/requirements.txt"
fi
if [ ! -x "$sau/.runtime/bin/python" ]; then
  (cd "$sau"; UV_PROJECT_ENVIRONMENT=.runtime uv sync --python 3.12 --frozen --no-install-project --no-dev
   uv pip install --python .runtime/bin/python 'tinycss2>=1.4,<2')
fi
if [ ! -f "$sau/conf.py" ]; then cp "$sau/conf.example.py" "$sau/conf.py"; fi
if [ "$fresh" = 1 ]; then
  python3 - "$rec" <<'PY'
from pathlib import Path
import sys,configparser
folder=Path(sys.argv[1])/'config'
path=folder/'config.ini'
cfg=configparser.RawConfigParser()
cfg.read(path,encoding='utf-8-sig')
cfg['录制设置'].update({'直播保存路径(不填则默认)':str(Path.home()/'Downloads'),
    '保存文件夹是否以作者区分':'是','原画|超清|高清|标清|流畅':'原画',
    '视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频':'ts','分段录制是否开启':'是',
    '视频分段时间(秒)':'1800','录制完成后自动转为mp4格式':'是','追加格式后删除原文件':'否'})
with path.open('w',encoding='utf-8-sig') as fd: cfg.write(fd)
urls=folder/'URL_config.ini'
urls.write_text("# https://live.douyin.com/直播间号\n",encoding="utf-8-sig")
print('请配置主播列表',urls)
PY
  touch "$base/initialized"
fi
if [ -s ../work/ggml-base-q5_1-complete.bin ] && [ ! -e "$base/ggml-base.bin" ]; then
  cp ../work/ggml-base-q5_1-complete.bin "$base/ggml-base.bin"
fi
test -f "$base/sense/ready" || test -s "${STUDIO_MODEL:-$base/ggml-base.bin}" || { echo "请设置 STUDIO_MODEL 指向本地中文 Whisper 模型"; exit 1; }
for cmd in python3 whisper-cli ffmpeg ffprobe; do command -v "$cmd"; done
test -f "${FFMPEG_SKILL:-$HOME/.agents/skills/ffmpeg-skill/scripts}/render.py"
(cd "$sau"; .runtime/bin/python -c 'from uploader.douyin_uploader.main import DouYinVideo')
(cd "$rec"; .venv/bin/python -c 'import httpx,execjs,loguru')
./studio help
