import gc
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .config import WHISPER_SAMPLE_RATE


def _register_nvidia_dlls() -> None:
    if sys.platform != "win32":
        return
    roots = list(sys.path)
    if getattr(sys, "frozen", False):
        roots.insert(0, sys._MEIPASS)
    for site in roots:
        nvidia_dir = Path(site) / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for bin_dir in nvidia_dir.glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


_register_nvidia_dlls()

from faster_whisper import WhisperModel  # noqa: E402
from faster_whisper.vad import collect_chunks, get_speech_timestamps  # noqa: E402

log = logging.getLogger(__name__)

MIN_AUDIO_SECONDS = 0.3

# Apple Silicon GPU (Metal) weights; device "auto"/"mlx" on macOS uses these, "cpu" stays on faster-whisper.
MLX_REPOS = {
    "medium": "mlx-community/whisper-medium-mlx",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
}


class Transcriber:
    def __init__(self, model: str, device: str, compute_type: str, language: str | None,
                 beam_size: int, vad_filter: bool, sample_rate: int):
        self.model_name = model
        self._requested_device = device
        self._requested_compute_type = compute_type
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self.beam_size = beam_size
        self.vad_filter = vad_filter
        if type(sample_rate) is not int or sample_rate != WHISPER_SAMPLE_RATE:
            raise ValueError(f"Whisper input must be {WHISPER_SAMPLE_RATE} Hz")
        self.sample_rate = sample_rate
        self._model: WhisperModel | str | None = None
        self._lock = threading.Lock()
        # MLX GPU streams are per-thread, so every mlx call must run on this one worker.
        self._mlx = ThreadPoolExecutor(1, thread_name_prefix="mlx") if sys.platform == "darwin" else None

    @property
    def ready(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            self._load_model(self.model_name)

    def _load_model(self, model_name: str) -> None:
        model, device, compute_type = self._create_model(model_name)
        self._model = model
        self.device = device
        self.compute_type = compute_type
        self.model_name = model_name

    def _create_model(self, model_name: str) -> tuple[WhisperModel | str, str, str]:
        requested = self._requested_device
        if sys.platform == "darwin" and requested in ("auto", "mlx"):
            from mlx_whisper.transcribe import ModelHolder, mx

            repo = MLX_REPOS[model_name]
            log.info("Loading %s on mlx (%s)", model_name, repo)
            self._mlx.submit(ModelHolder.get_model, repo, mx.float16).result()
            return repo, "mlx", "float16"
        if requested in ("auto", "cuda"):
            compute_type = self._requested_compute_type
            try:
                log.info("Loading %s on cuda/%s", model_name, compute_type)
                model = WhisperModel(model_name, device="cuda", compute_type=compute_type)
                return model, "cuda", compute_type
            except Exception as exc:
                if requested == "cuda":
                    raise
                log.warning("CUDA load failed (%s); falling back to CPU int8", exc)
        log.info("Loading %s on cpu/int8", model_name)
        return WhisperModel(model_name, device="cpu", compute_type="int8"), "cpu", "int8"

    def switch_model(self, model_name: str) -> None:
        with self._lock:
            previous = self.model_name if self.ready else None
            if previous == model_name:
                return
            # Release the old model before allocating the new one to limit peak GPU memory.
            try:
                self._release_model()
                self._load_model(model_name)
            except Exception:
                if previous is not None:
                    try:
                        self._load_model(previous)
                    except Exception:
                        log.exception("Could not restore previous model %s", previous)
                raise

    def _release_model(self) -> None:
        if not self.ready:
            return
        self._model = None
        if self.device == "mlx":
            from mlx_whisper.transcribe import ModelHolder

            self._mlx.submit(setattr, ModelHolder, "model", None).result()
        gc.collect()

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < MIN_AUDIO_SECONDS * self.sample_rate:
            return ""
        with self._lock:
            if self._model is None:
                self._load_model(self.model_name)
            if self.device == "mlx":
                return self._transcribe_mlx(audio)
            segments, _ = self._model.transcribe(
                audio,
                language=self.language,
                beam_size=self.beam_size,
                vad_filter=self.vad_filter,
            )
            return " ".join(s.text.strip() for s in segments).strip()

    def _transcribe_mlx(self, audio: np.ndarray) -> str:
        import mlx_whisper

        if self.vad_filter:
            # mlx-whisper has no VAD; reuse faster-whisper's Silero VAD so silence doesn't hallucinate text.
            speech = get_speech_timestamps(audio, sampling_rate=self.sample_rate)
            if not speech:
                return ""
            audio = np.concatenate(collect_chunks(audio, speech, sampling_rate=self.sample_rate)[0])
        # beam_size is ignored: mlx-whisper only implements greedy decoding.
        result = self._mlx.submit(
            mlx_whisper.transcribe, audio, path_or_hf_repo=self._model, language=self.language,
        ).result()
        return result["text"].strip()
