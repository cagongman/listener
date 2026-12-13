import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from listener.config import Config, WHISPER_SAMPLE_RATE, load_config, save_config
from listener.transcriber import Transcriber


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"

    def test_invalid_config_uses_defaults_without_changing_original(self):
        for original in (
            b'{"model":',
            b'["large-v3"]',
            b'{"beam_size": true}',
            b'{"vad_filter": "false"}',
            b'{"input_device": 0}',
            b'{"sample_rate": 48000}',
            b'{"sample_rate": 16000.0}',
            b'{"device": "unknown"}',
        ):
            with self.subTest(original=original):
                self.path.write_bytes(original)
                with self.assertLogs("listener.config", "WARNING"):
                    self.assertEqual(load_config(self.path), Config())
                self.assertEqual(self.path.read_bytes(), original)

    def test_partial_config_with_unknown_fields_loads(self):
        self.path.write_text('{"model": "medium", "language": null, "future_key": 1}', encoding="utf-8-sig")
        self.assertEqual(load_config(self.path), Config(model="medium", language=None))

    def test_save_replaces_the_config_and_cleans_up_temporary_file(self):
        save_config(Config(), self.path)
        update = Config(model="medium")
        save_config(update, self.path)
        self.assertEqual(load_config(self.path), update)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replace_failure_preserves_previous_config_and_cleans_up(self):
        save_config(Config(), self.path)
        original = self.path.read_bytes()
        with patch("listener.config.os.replace", side_effect=OSError("write blocked")):
            with self.assertRaisesRegex(OSError, "write blocked"):
                save_config(Config(model="medium"), self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_transcriber_rejects_a_rate_whisper_cannot_use(self):
        with self.assertRaisesRegex(ValueError, "16000"):
            Transcriber("medium", "cpu", "int8", "ko", 5, True, 48000)
        transcriber = Transcriber("medium", "cpu", "int8", "ko", 5, True, Config().sample_rate)
        self.assertEqual(transcriber.sample_rate, WHISPER_SAMPLE_RATE)


if __name__ == "__main__":
    unittest.main()

