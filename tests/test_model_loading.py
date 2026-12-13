import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

from listener.app import App, State
from listener.transcriber import Transcriber


class TranscriberTests(unittest.TestCase):
    def setUp(self):
        platform = patch("listener.transcriber.sys.platform", "win32")
        whisper = patch("listener.transcriber.WhisperModel")
        platform.start()
        self.whisper = whisper.start()
        self.addCleanup(platform.stop)
        self.addCleanup(whisper.stop)

    def create_transcriber(self, device):
        return Transcriber("medium", device, "float16", "ko", 5, True, 16000)

    def test_auto_falls_back_on_switch_and_retries_cuda_after_cpu(self):
        model = self.create_transcriber("auto")
        self.whisper.side_effect = [Mock(), RuntimeError("CUDA unavailable"), Mock(), Mock()]
        model.load()
        self.assertEqual((model.device, model.compute_type), ("cuda", "float16"))
        with self.assertLogs("listener.transcriber", "WARNING"):
            model.switch_model("large-v3")
        self.assertEqual((model.model_name, model.device, model.compute_type), ("large-v3", "cpu", "int8"))
        model.switch_model("medium")
        self.assertEqual((model.device, model.compute_type), ("cuda", "float16"))
        self.assertEqual(
            self.whisper.call_args_list,
            [
                call("medium", device="cuda", compute_type="float16"),
                call("large-v3", device="cuda", compute_type="float16"),
                call("large-v3", device="cpu", compute_type="int8"),
                call("medium", device="cuda", compute_type="float16"),
            ],
        )

    def test_explicit_cuda_reports_failure_without_cpu_fallback(self):
        model = self.create_transcriber("cuda")
        self.whisper.side_effect = RuntimeError("CUDA unavailable")
        with self.assertRaisesRegex(RuntimeError, "CUDA unavailable"):
            model.load()
        self.assertFalse(model.ready)
        self.whisper.assert_called_once_with("medium", device="cuda", compute_type="float16")

    def test_failed_switch_restores_previous_model_and_transcription(self):
        model = self.create_transcriber("cpu")
        restored_model = Mock()
        restored_model.transcribe.return_value = ([SimpleNamespace(text="restored")], None)
        self.whisper.side_effect = [Mock(), RuntimeError("new model failed"), restored_model]
        model.load()
        with self.assertRaisesRegex(RuntimeError, "new model failed"):
            model.switch_model("large-v3")
        self.assertTrue(model.ready)
        self.assertEqual(model.model_name, "medium")
        self.assertEqual(model.transcribe(np.zeros(16000, dtype=np.float32)), "restored")

    def test_restore_failure_leaves_previous_name_available_for_retry(self):
        model = self.create_transcriber("cpu")
        self.whisper.side_effect = [
            Mock(), RuntimeError("new model failed"), RuntimeError("restore also failed"), Mock(),
        ]
        model.load()
        with self.assertLogs("listener.transcriber", "ERROR"):
            with self.assertRaisesRegex(RuntimeError, "new model failed"):
                model.switch_model("large-v3")
        self.assertFalse(model.ready)
        self.assertEqual(model.model_name, "medium")
        model.switch_model("medium")
        self.assertTrue(model.ready)


class ModelMenuTests(unittest.TestCase):
    def setUp(self):
        self.app = App.__new__(App)
        self.app.state = State.LOADING
        self.app._state_lock = threading.Lock()
        self.app.cfg = SimpleNamespace(model="medium")
        self.app._set_state = Mock(side_effect=lambda state: setattr(self.app, "state", state))
        self.app._notify_model_problem = Mock()
        self.app.transcriber = Mock(model_name="medium", ready=False)

    def test_initial_failure_shows_error_and_same_model_can_be_retried(self):
        self.app.transcriber.load.side_effect = RuntimeError("download failed")
        with self.assertLogs("listener.app", "ERROR"):
            self.app._load_model()
        self.assertEqual(self.app.state, State.MODEL_ERROR)
        self.app._notify_model_problem.assert_called_once()

        def succeed(name):
            self.app.transcriber.ready = True

        self.app.transcriber.switch_model.side_effect = succeed
        with patch("listener.app.threading.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))
            self.app._switch_model("medium")
        self.app.transcriber.switch_model.assert_called_once_with("medium")
        self.assertEqual(self.app.state, State.IDLE)

    def test_failed_switch_with_ready_previous_model_does_not_save(self):
        self.app.transcriber.ready = True
        self.app.transcriber.switch_model.side_effect = RuntimeError("switch failed")
        with patch("listener.app.save_config") as save:
            with self.assertLogs("listener.app", "ERROR"):
                self.app._load_model("large-v3")
        self.assertEqual(self.app.state, State.IDLE)
        self.assertEqual(self.app.cfg.model, "medium")
        save.assert_not_called()

    def test_successful_switch_saves_selection(self):
        self.app.transcriber.ready = True
        with patch("listener.app.save_config") as save:
            self.app._load_model("large-v3")
        self.assertEqual(self.app.state, State.IDLE)
        self.assertEqual(self.app.cfg.model, "large-v3")
        save.assert_called_once_with(self.app.cfg)

    def test_save_failure_leaves_successfully_loaded_model_usable(self):
        self.app.transcriber.ready = True
        with patch("listener.app.save_config", side_effect=OSError("disk error")):
            with self.assertLogs("listener.app", "ERROR"):
                self.app._load_model("large-v3")
        self.assertEqual(self.app.state, State.IDLE)
        self.app._notify_model_problem.assert_called_once()


if __name__ == "__main__":
    unittest.main()

