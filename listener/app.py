import ctypes
import enum
import logging
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

if sys.platform == "win32":
    import winsound
else:
    from AppKit import NSSound
    from PyObjCTools.AppHelper import callAfter

import pystray
from PIL import Image, ImageDraw

from .audio import Recorder, input_devices
from .config import APP_DIR, AVAILABLE_MODELS, Config, load_config, save_config
from .hotkey import Hotkey
from .inject import capture_paste_target, paste_text
from .transcriber import Transcriber

log = logging.getLogger(__name__)


# ponytail: fixed wait so the start beep plays before a Bluetooth headset switches profile; raise it if the beep is still cut off.
START_BEEP_SECONDS = 0.3
MAX_RECORDING_SECONDS = 120
SOUND_DIR = Path(__file__).resolve().parent / "assets" / "sounds"


class State(enum.Enum):
    LOADING = "loading"
    MODEL_ERROR = "model error"
    IDLE = "idle"
    RECORDING = "recording"
    PROCESSING = "processing"


COLORS = {
    State.LOADING: (128, 128, 128),
    State.MODEL_ERROR: (160, 65, 180),
    State.IDLE: (60, 160, 80),
    State.RECORDING: (220, 50, 50),
    State.PROCESSING: (230, 180, 40),
}


def make_icon(color: tuple[int, int, int], size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, size - 4, size - 4), fill=color)
    d.rounded_rectangle((size * 0.38, size * 0.2, size * 0.62, size * 0.6), radius=8, fill=(255, 255, 255))
    d.rectangle((size * 0.48, size * 0.6, size * 0.52, size * 0.78), fill=(255, 255, 255))
    return img


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = State.LOADING
        self._state_lock = threading.Lock()
        self._recording_timer: threading.Timer | None = None
        self._recording_number = 0
        self._closing = False
        self._sounds = {}
        self._paste_target = None
        self.recorder = Recorder(cfg.sample_rate, cfg.input_device)
        self.transcriber = Transcriber(
            cfg.model, cfg.device, cfg.compute_type, cfg.language,
            cfg.beam_size, cfg.vad_filter, cfg.sample_rate,
        )
        self.icon = pystray.Icon("listener", make_icon(COLORS[State.LOADING]), "Listener", menu=self._menu())
        self.hotkey: Hotkey | None = None
        self._devices = input_devices()

    def _menu(self) -> pystray.Menu:
        def model_item(name: str):
            return pystray.MenuItem(
                name,
                lambda: self._switch_model(name),
                checked=lambda item: self.transcriber.ready and self.transcriber.model_name == name,
                radio=True,
            )

        def device_item(label: str, name: str):
            return pystray.MenuItem(
                label,
                lambda: self._switch_device(name),
                checked=lambda item: self.cfg.input_device == name,
                radio=True,
            )

        def device_menu():
            yield device_item("시스템 기본", "")
            yield pystray.Menu.SEPARATOR
            for name in self._devices:
                yield device_item(name, name)
            yield pystray.Menu.SEPARATOR
            yield pystray.MenuItem("목록 새로고침", self._rescan_devices)

        model_menu = pystray.Menu(
            *(model_item(name) for name in AVAILABLE_MODELS),
            pystray.MenuItem(
                "현재 모델 다시 로드",
                lambda: self._switch_model(self.transcriber.model_name),
                visible=lambda item: self.state == State.MODEL_ERROR,
            ),
        )

        return pystray.Menu(
            pystray.MenuItem(lambda item: f"상태: {self.state.value} ({self.transcriber.device})", None, enabled=False),
            pystray.MenuItem(f"단축키: {self.cfg.hotkey}", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "모델", model_menu,
                enabled=lambda item: self.state in (State.IDLE, State.MODEL_ERROR),
            ),
            pystray.MenuItem("마이크", pystray.Menu(device_menu)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("종료", self._quit),
        )

    def _set_state(self, state: State) -> None:
        self.state = state
        if sys.platform == "darwin":
            callAfter(self._refresh_icon, state)  # AppKit UI must be touched on the main thread
        else:
            self._refresh_icon(state)

    def _refresh_icon(self, state: State) -> None:
        self.icon.icon = make_icon(COLORS[state])
        self.icon.title = f"Listener - {state.value}"
        self.icon.update_menu()

    def _beep(self, start: bool) -> None:
        path = SOUND_DIR / ("record_start.wav" if start else "record_stop.wav")
        try:
            if sys.platform == "darwin":
                # Keep NSSound objects alive during asynchronous playback.
                if start not in self._sounds:
                    self._sounds[start] = NSSound.alloc().initWithContentsOfFile_byReference_(str(path), False)
                sound = self._sounds[start]
                if sound is None or not sound.play():
                    raise RuntimeError(f"Cannot play {path}")
                if start:
                    time.sleep(START_BEEP_SECONDS)
            else:
                # Wait until the cue finishes before opening the microphone.
                winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
        except (OSError, RuntimeError):
            log.warning("Could not play recording cue: %s", path, exc_info=True)

    def _on_toggle(self) -> None:
        with self._state_lock:
            if self._closing:
                return
            if self.state == State.IDLE:
                self._paste_target = capture_paste_target()
                # Play the cue before opening the mic so Bluetooth profile switching doesn't cut it off.
                try:
                    self._beep(True)
                    self.recorder.start()
                except Exception as error:
                    self._report_recording_error("시작", error)
                    return
                self._set_state(State.RECORDING)
                self._start_recording_timer()
            elif self.state == State.RECORDING:
                self._finish_recording()
            else:
                log.info("Hotkey ignored in state %s", self.state.value)

    def _start_recording_timer(self) -> None:
        self._recording_number += 1
        self._recording_timer = threading.Timer(
            MAX_RECORDING_SECONDS, self._on_recording_timeout, args=(self._recording_number,),
        )
        self._recording_timer.daemon = True
        self._recording_timer.start()

    def _cancel_recording_timer(self) -> None:
        if self._recording_timer is not None:
            self._recording_timer.cancel()
            self._recording_timer = None

    def _on_recording_timeout(self, recording_number: int) -> None:
        with self._state_lock:
            if not self._closing and self.state == State.RECORDING and recording_number == self._recording_number:
                self._finish_recording()

    def _finish_recording(self) -> None:
        self._cancel_recording_timer()
        try:
            audio = self.recorder.stop()
        except Exception as error:
            self._set_state(State.IDLE)
            self._report_recording_error("종료", error)
            return
        self._set_state(State.PROCESSING)
        threading.Thread(target=self._beep, args=(False,), daemon=True).start()
        threading.Thread(target=self._process, args=(audio,), daemon=True).start()

    def _report_recording_error(self, action: str, error: Exception) -> None:
        log.exception("Recording failed (%s)", action)
        try:
            if self.icon.HAS_NOTIFICATION:
                self.icon.notify(f"녹음 {action} 실패: {error}", "Listener")
        except Exception:
            log.exception("Could not display the recording error")

    def _process(self, audio) -> None:
        started = time.monotonic()
        outcome = "failed"
        try:
            text = self.transcriber.transcribe(audio)
            if not text:
                outcome = "empty"
            elif paste_text(text, self._paste_target):
                outcome = "input_sent"
            else:
                outcome = "input_skipped"
        except Exception as exc:
            log.warning("Dictation failed (%s)", type(exc).__name__)
        finally:
            log.info(
                "Dictation: outcome=%s audio=%.1fs processing=%.2fs",
                outcome, audio.size / self.cfg.sample_rate, time.monotonic() - started,
            )
            with self._state_lock:
                self._set_state(State.IDLE)

    def _switch_model(self, name: str) -> None:
        with self._state_lock:
            if self.state not in (State.IDLE, State.MODEL_ERROR):
                return
            if self.transcriber.ready and name == self.transcriber.model_name:
                return
            self._set_state(State.LOADING)

        threading.Thread(target=self._load_model, args=(name,), daemon=True).start()

    def _notify_model_problem(self, message: str) -> None:
        try:
            self.icon.notify(message, "Listener")
        except Exception:
            log.warning("Could not show model notification", exc_info=True)

    def _switch_device(self, name: str) -> None:
        with self._state_lock:
            if self.state == State.RECORDING:
                return
            self.recorder.device = name or None
            self.cfg.input_device = name
            save_config(self.cfg)
        log.info("Input device: %s", name or "system default")
        self.icon.update_menu()

    def _rescan_devices(self) -> None:
        with self._state_lock:
            if self.state == State.RECORDING:  # re-initializing PortAudio would kill the open stream
                return
            self._devices = input_devices(rescan=True)
        self.icon.update_menu()

    def _load_model(self, name: str | None = None) -> None:
        message = None
        try:
            if name is None:
                self.transcriber.load()
            else:
                self.transcriber.switch_model(name)
        except Exception:
            log.exception("Could not load model %s", name or self.transcriber.model_name)
            if self.transcriber.ready:
                message = "모델 전환에 실패했습니다. 기존 모델로 돌아갔습니다."
            else:
                message = "모델 로드 실패. 모델 메뉴에서 다시 시도하거나 다른 모델을 선택하세요."
        else:
            log.info("Ready: %s on %s", self.transcriber.model_name, self.transcriber.device)

        with self._state_lock:
            if name is not None and message is None and name != self.cfg.model:
                self.cfg.model = name
                try:
                    save_config(self.cfg)
                except OSError:
                    log.exception("Could not save model selection")
                    message = "모델이 전환됐지만 설정 파일에 저장하지 못했습니다."
            self._set_state(State.IDLE if self.transcriber.ready else State.MODEL_ERROR)
        if message is not None:
            self._notify_model_problem(message)

    def _quit(self) -> None:
        with self._state_lock:
            self._closing = True
            self._cancel_recording_timer()
            if self.recorder.recording:
                try:
                    self.recorder.stop()
                except Exception:
                    log.exception("Could not stop recording on exit")
        try:
            if self.hotkey:
                self.hotkey.remove()
        finally:
            self.icon.stop()

    def _start_hotkey(self) -> None:
        if sys.platform == "darwin":
            from ApplicationServices import AXIsProcessTrusted, AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

            # The key event tap only works once Accessibility is granted: show the system prompt,
            # then wait for the grant so the user doesn't have to restart the app.
            if not AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}):
                log.warning("Waiting for Accessibility permission (System Settings > Privacy & Security)")
                while not AXIsProcessTrusted():
                    time.sleep(1)
                log.info("Accessibility granted")
        self.hotkey = Hotkey(self.cfg.hotkey, self._on_toggle)

    def run(self) -> None:
        if sys.platform == "win32" and not ctypes.windll.shell32.IsUserAnAdmin():
            log.warning("Not running as administrator: hotkey and paste will not work in elevated windows")
        threading.Thread(target=self._start_hotkey, daemon=True).start()
        threading.Thread(target=self._load_model, daemon=True).start()
        self.icon.run()


def main() -> None:
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    if getattr(sys, "frozen", False):
        file_handler = RotatingFileHandler(
            APP_DIR / "listener.log", maxBytes=1_048_576, backupCount=3, encoding="utf-8",
        )
        logging.basicConfig(level=logging.INFO, format=fmt, handlers=[file_handler])
    else:
        logging.basicConfig(level=logging.INFO, format=fmt)
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    App(load_config()).run()
