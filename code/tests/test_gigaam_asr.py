import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gigaam_asr import gigaam_weights, recognize_gigaam
from pipeline import meeting_asr_backend


class GigaAMTests(unittest.TestCase):
    def test_config_requires_local_assets_before_loading_the_package(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"GIGAAM_MODEL_DIR": directory}):
            with self.assertRaisesRegex(FileNotFoundError, "v4_rnnt.ckpt"):
                gigaam_weights()
            (Path(directory) / "v4_rnnt.ckpt").write_bytes(b"damaged")
            with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
                gigaam_weights()

    def test_uses_e2e_words_and_preserves_segment_when_word_timing_is_unavailable(self):
        model = Mock()
        segments = [
            SimpleNamespace(text="Добрый день.", start=2, end=3, words=[
                SimpleNamespace(text="Добрый", start=2, end=2.4),
                SimpleNamespace(text="день.", start=2.4, end=3),
            ]),
            SimpleNamespace(text="Следующий вопрос.", start=4, end=5, words=None),
            SimpleNamespace(text="  ", start=6, end=7, words=None),
        ]
        model.transcribe_longform.return_value = {"e2e": SimpleNamespace(segments=segments)}
        load = Mock(return_value=model)
        base = Path("/prepared-models")
        with patch("gigaam_asr.gigaam_weights", return_value=base), patch.dict("sys.modules", {"gigaam": SimpleNamespace(load_model=load)}):
            words = recognize_gigaam(Path("input.wav"))
        self.assertEqual(words, [
            {"start": 2.0, "end": 2.4, "text": "Добрый"},
            {"start": 2.4, "end": 3.0, "text": "день."},
            {"start": 4.0, "end": 5.0, "text": "Следующий вопрос."},
        ])
        load.assert_called_once_with(str(base / "v4_rnnt.ckpt"), device="cpu", fp16_encoder=False)
        _, kwargs = model.transcribe_longform.call_args
        self.assertIs(kwargs["word_timestamps"], True)
        self.assertEqual(kwargs["vad_model_path"], str(base / "vad.ckpt"))

    def test_backend_is_explicit_and_old_environment_remains_compatible(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(meeting_asr_backend(), "whisper")
        with patch.dict(os.environ, {"ASR_BACKEND": "gigaam"}):
            self.assertEqual(meeting_asr_backend(), "gigaam")
        with patch.dict(os.environ, {"ASR_BACKEND": "external"}):
            with self.assertRaises(ValueError):
                meeting_asr_backend()
