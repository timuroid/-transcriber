"""Local GigaAM-v4 RNN-T inference with preverified release assets."""

import hashlib
import os
from pathlib import Path


def gigaam_weights() -> Path:
    configured = os.getenv("GIGAAM_MODEL_DIR")
    root = Path(configured).expanduser() if configured else Path.home() / ".cache" / "meeting-transcriber" / "gigaam-v4"
    manifest = Path(__file__).with_name("gigaam-v4.sha256")
    for line in manifest.read_text(encoding="ascii").splitlines():
        expected, name = line.split()
        asset = root / name
        if not asset.is_file():
            raise FileNotFoundError(f"Подготовьте файлы GigaAM-v4 в {root}: отсутствует {name}")
        with asset.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                raise ValueError(f"Контрольная сумма GigaAM-v4 не совпадает: {name}")
    return root


def recognize_gigaam(wav: Path) -> list[dict]:
    root = gigaam_weights()
    from gigaam import load_model

    model = load_model(str((root / "v4_rnnt.ckpt").resolve()), device="cpu", fp16_encoder=False)
    transcription = model.transcribe_longform(
        str(wav), word_timestamps=True, fr_batch_size=2, vad_batch_size=8,
        vad_model_path=str((root / "vad.ckpt").resolve()),
    )["e2e"]
    return [
        {"start": float(word.start), "end": float(word.end), "text": word.text}
        for segment in transcription.segments
        for word in (segment.words or [segment])
        if word.text.strip()
    ]
