import logging
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from listener import app


class DictationLogTests(unittest.TestCase):
    def test_transcript_and_exception_detail_are_excluded(self):
        listener = app.App.__new__(app.App)
        listener._state_lock = threading.Lock()
        listener._set_state = Mock()
        listener._paste_target = (1,)
        listener.cfg = SimpleNamespace(sample_rate=16000)
        listener.transcriber = Mock()
        listener.transcriber.transcribe.side_effect = [
            "sensitive transcript", RuntimeError("sensitive exception"),
        ]
        audio = SimpleNamespace(size=16000)
        with patch.object(app, "paste_text", return_value=True), self.assertLogs(app.log) as logs:
            listener._process(audio)
            listener._process(audio)
        text = "\n".join(logs.output)
        self.assertIn("outcome=input_sent audio=1.0s processing=", text)
        self.assertIn("outcome=failed", text)
        self.assertIn("RuntimeError", text)
        self.assertNotIn("sensitive", text)

    def test_frozen_log_rotates_and_bounds_backup_count(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(sys, "frozen", True, create=True), \
             patch.object(app, "APP_DIR", Path(folder)), \
             patch.object(app.logging, "basicConfig") as config, \
             patch.object(app, "load_config"), patch.object(app, "App"):
            app.main()
            handler = config.call_args.kwargs["handlers"][0]
            try:
                for _ in range(12):
                    handler.emit(logging.LogRecord("listener", logging.INFO, "", 0, "x" * 600_000, (), None))
            finally:
                handler.close()
            files = sorted(Path(folder).glob("listener.log*"))
            self.assertEqual([p.name for p in files], ["listener.log", "listener.log.1", "listener.log.2", "listener.log.3"])
            self.assertTrue(all(path.stat().st_size <= handler.maxBytes for path in files))
