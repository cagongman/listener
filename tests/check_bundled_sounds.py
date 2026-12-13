"""Check both recording cues in the latest local PyInstaller build."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "listener" / "assets" / "sounds"
BUNDLE = ROOT / "dist" / ("Listener.app" if sys.platform == "darwin" else "Listener")


def main() -> None:
    for name in ("record_start.wav", "record_stop.wav"):
        expected = (SOURCE / name).read_bytes()
        candidates = [path for path in BUNDLE.rglob(name) if path.is_file()]
        if not candidates or any(path.read_bytes() != expected for path in candidates):
            raise SystemExit(f"{name}: missing or different from source in {BUNDLE}")
        print(f"{name}: bundled cue matches source")


if __name__ == "__main__":
    main()
