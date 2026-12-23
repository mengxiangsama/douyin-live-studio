import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("STUDIO_HOME", Path.home() / "Library/Application Support/DouyinLiveStudio")).resolve()
SKILL = Path(os.environ.get("FFMPEG_SKILL", Path.home() / ".agents/skills/ffmpeg-skill/scripts"))
REC = Path(os.environ.get("RECORDER", ROOT.parent / "outputs/DouyinLiveRecorder")).resolve()
SAU = Path(os.environ.get("SAU", ROOT.parent / "social-auto-upload")).resolve()
SOCKET = HOME / "studio.sock"


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
    os.replace(tmp.name, path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def identity(path):
    s = path.stat()
    return [s.st_size, s.st_mtime_ns]
