import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from listener.app import App, State
from listener.audio import Recorder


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
