"""Start the console recorder and offline editor using the recorder's Python."""
import os
import sys
from pathlib import Path

if __name__ == '__main__':
    os.execv(str(Path(__file__).with_name('studio').resolve()),['studio','record',*sys.argv[1:]])
