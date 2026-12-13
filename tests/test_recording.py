import threading
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from listener.app import App, State
from listener.audio import Recorder
from listener.hotkey import Hotkey


class RecorderTests(unittest.TestCase):
    def test_failed_start_closes_stream_and_can_retry(self):
        recorder = Recorder()
        broken, healthy = Mock(), Mock()
        broken.start.side_effect = RuntimeError("cannot start")
        with patch.object(recorder, "_open", side_effect=[broken, healthy]):
            with self.assertRaisesRegex(RuntimeError, "cannot start"):
                recorder.start()
            broken.close.assert_called_once_with(ignore_errors=False)
            self.assertFalse(recorder.recording)
            recorder.start()
            self.assertTrue(recorder.recording)
            recorder.stop()

    def test_failed_stop_closes_stream_and_discards_chunks(self):
        recorder = Recorder()
        broken, healthy = Mock(), Mock()
        broken.stop.side_effect = RuntimeError("cannot stop")
        with patch.object(recorder, "_open", side_effect=[broken, healthy]):
            recorder.start()
            recorder._callback(np.ones((1, 1)), 1, None, None)
            with self.assertRaisesRegex(RuntimeError, "cannot stop"):
                recorder.stop()
            broken.close.assert_called_once_with(ignore_errors=False)
            self.assertFalse(recorder.recording)
            recorder.start()
            self.assertEqual(recorder.stop().size, 0)


class RecordingAppTests(unittest.TestCase):
    def setUp(self):
        self.app = App.__new__(App)
        self.app.state = State.IDLE
        self.app._state_lock = threading.Lock()
        self.app._recording_timer = None
        self.app._recording_number = 0
        self.app._closing = False
        self.enterContext(patch('listener.app.capture_paste_target'))
        self.timer_factory = self.enterContext(patch("listener.app.threading.Timer"))
        self.app.recorder = Mock()
        self.app.icon = Mock(HAS_NOTIFICATION=True)
        self.app._beep = Mock()
        self.app._set_state = lambda state: setattr(self.app, "state", state)

    def test_failed_start_stays_idle_and_can_retry(self):
        self.app.recorder.start.side_effect = [RuntimeError("unavailable"), None]
        with self.assertLogs("listener.app", "ERROR"):
            self.app._on_toggle()
        self.assertEqual(self.app.state, State.IDLE)
        self.app.icon.notify.assert_called_once()
        self.assertIn("unavailable", self.app.icon.notify.call_args.args[0])
        self.app._on_toggle()
        self.assertEqual(self.app.state, State.RECORDING)

    def test_failed_stop_returns_to_idle_and_can_retry(self):
        self.app.state = State.RECORDING
        self.app.recorder.stop.side_effect = RuntimeError("disconnected")
        with self.assertLogs("listener.app", "ERROR"):
            self.app._on_toggle()
        self.assertEqual(self.app.state, State.IDLE)
        self.app.icon.notify.assert_called_once()
        self.assertIn("disconnected", self.app.icon.notify.call_args.args[0])
        self.app._on_toggle()
        self.assertEqual(self.app.state, State.RECORDING)

    def test_recording_timeout_uses_normal_transcription_path(self):
        self.app._on_toggle()
        timer = self.timer_factory.return_value
        timer.start.assert_called_once()
        self.app._process = Mock()
        _, timeout = self.timer_factory.call_args.args
        args = self.timer_factory.call_args.kwargs["args"]
        with patch("listener.app.threading.Thread") as worker:
            timeout(*args)
        self.app.recorder.stop.assert_called_once()
        timer.cancel.assert_called_once()
        self.assertEqual(self.app.state, State.PROCESSING)
        worker.assert_any_call(
            target=self.app._process, args=(self.app.recorder.stop.return_value,), daemon=True,
        )


    def test_manual_and_automatic_stop_use_the_target_captured_before_the_cue(self):
        target = (100, 200, 300)
        for method in ("manual", "timer"):
            with self.subTest(method=method):
                capture = Mock(return_value=target)
                events = Mock()
                events.attach_mock(capture, "capture")
                events.attach_mock(self.app._beep, "beep")
                events.attach_mock(self.app.recorder.start, "start")
                self.app.cfg = Mock(sample_rate=16000)
                self.app.transcriber = Mock()
                self.app.transcriber.transcribe.return_value = "dictation"
                self.app.recorder.stop.return_value = np.zeros(16000)

                with patch("listener.app.capture_paste_target", capture):
                    self.app._on_toggle()
                self.assertEqual(events.mock_calls[:3], [call.capture(), call.beep(True), call.start()])

                with patch("listener.app.threading.Thread") as worker:
                    if method == "manual":
                        self.app._on_toggle()
                    else:
                        _, on_timeout = self.timer_factory.call_args.args
                        on_timeout(*self.timer_factory.call_args.kwargs["args"])
                task = worker.call_args.kwargs
                with patch("listener.app.paste_text", return_value=True) as paste:
                    task["target"](*task["args"])
                paste.assert_called_once_with("dictation", target)
                self.assertEqual(self.app.state, State.IDLE)

    def test_cancelled_timeout_cannot_stop_the_next_recording(self):
        with patch("listener.app.threading.Thread"):
            self.app._on_toggle()
            _, timeout = self.timer_factory.call_args.args
            old_args = self.timer_factory.call_args.kwargs["args"]
            self.app._on_toggle()
        self.app.state = State.IDLE
        self.app._on_toggle()
        timeout(*old_args)
        self.assertEqual(self.app.state, State.RECORDING)
        self.app.recorder.stop.assert_called_once()


class HotkeyTests(unittest.TestCase):
    def test_repeated_windows_keydown_requires_chord_key_release(self):
        hotkey = Hotkey.__new__(Hotkey)
        hotkey._dispatch = Mock()
        hotkey._windows_held = False
        hotkey._windows_keys = {1, 2}
        hotkey._windows_press()
        hotkey._windows_press()
        hotkey._windows_release(Mock(scan_code=3))
        hotkey._windows_press()
        hotkey._dispatch.assert_called_once()
        hotkey._windows_release(Mock(scan_code=2))
        hotkey._windows_press()
        self.assertEqual(hotkey._dispatch.call_count, 2)

    def test_toggle_dispatch_is_serial_and_does_not_queue(self):
        hotkey = Hotkey.__new__(Hotkey)
        hotkey._dispatch_lock = threading.Lock()
        hotkey._on_toggle = Mock()
        with patch("listener.hotkey.threading.Thread") as worker:
            hotkey._dispatch()
            hotkey._dispatch()
            worker.assert_called_once_with(target=hotkey._run_toggle, daemon=True)
            self.assertFalse(hotkey._on_toggle.called)
            hotkey._run_toggle()
            hotkey._on_toggle.assert_called_once()
            hotkey._dispatch()
            self.assertEqual(worker.call_count, 2)
            hotkey._run_toggle()
