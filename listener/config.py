import json
import logging
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

if not getattr(sys, "frozen", False):
    APP_DIR = Path(__file__).resolve().parent.parent
elif sys.platform == "darwin":
    # Writing inside Listener.app breaks its code signature; keep config/log in the user's Library.
    APP_DIR = Path.home() / "Library" / "Application Support" / "Listener"
    APP_DIR.mkdir(parents=True, exist_ok=True)
else:
    APP_DIR = Path(sys.executable).parent
CONFIG_PATH = APP_DIR / "config.json"

AVAILABLE_MODELS = ["medium", "large-v3"] + (["large-v3-turbo"] if sys.platform == "darwin" else [])
WHISPER_SAMPLE_RATE = 16000
DEVICES = {"auto", "cpu", "mlx"} if sys.platform == "darwin" else {"auto", "cpu", "cuda"}
COMPUTE_TYPES = {
    "auto", "default", "int8", "int8_float32", "int8_float16", "int8_bfloat16",
    "int16", "float16", "float32", "bfloat16",
}

log = logging.getLogger(__name__)


@dataclass
class Config:
    model: str = "large-v3"
    device: str = "auto"
    compute_type: str = "float16"
    language: str | None = "ko"
    hotkey: str = "ctrl+alt+m"
    beam_size: int = 5
    vad_filter: bool = True
    sample_rate: int = WHISPER_SAMPLE_RATE
    input_device: str = ""  # sounddevice name (substring ok); "" = system default

    def __post_init__(self) -> None:
        for field in ("model", "device", "compute_type", "hotkey"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
        if self.device not in DEVICES:
            raise ValueError("device is not supported on this platform")
        if self.compute_type not in COMPUTE_TYPES:
            raise ValueError("compute_type is not supported")
        if self.language is not None and (
            not isinstance(self.language, str) or not self.language.strip()
        ):
            raise ValueError("language must be a non-empty string or null")
        if type(self.beam_size) is not int or self.beam_size < 1:
            raise ValueError("beam_size must be a positive integer")
        if type(self.vad_filter) is not bool:
            raise ValueError("vad_filter must be a boolean")
        if type(self.sample_rate) is not int or self.sample_rate != WHISPER_SAMPLE_RATE:
            raise ValueError(f"sample_rate must be {WHISPER_SAMPLE_RATE}")
        if not isinstance(self.input_device, str):
            raise ValueError("input_device must be a string")


def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        known = {k: v for k, v in data.items() if k in Config.__dataclass_fields__}
        return Config(**known)
    except FileNotFoundError:
        return Config()
    except (OSError, ValueError) as exc:
        log.warning("Could not load %s: %s. Using default settings.", path, exc)
        return Config()


def save_config(cfg: Config, path: Path = CONFIG_PATH) -> None:
    data = asdict(cfg)
    Config(**data)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
