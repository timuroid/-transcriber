"""Local ASR and speaker diarization for one mixed audio track."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path


def meeting_asr_backend() -> str:
    backend = os.getenv("ASR_BACKEND", "whisper")
    if backend not in {"whisper", "gigaam"}:
        raise ValueError("ASR_BACKEND должен быть whisper или gigaam")
    return backend


SPEAKER_MODEL_SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"


def ensure_speaker_model() -> None:
    target = Path.home() / ".wespeaker" / "en" / "model.onnx"
    if not target.is_file():
        raise FileNotFoundError(f"Подготовьте локальные веса WeSpeaker: {target}")
    if hashlib.sha256(target.read_bytes()).hexdigest() != SPEAKER_MODEL_SHA256:
        raise ValueError("Локальная модель разделения голосов не совпадает с проверенной версией")


def load_local_whisper(model_name):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device="cpu", compute_type="int8", local_files_only=True)


def _overlap(start: float, end: float, left: float, right: float) -> float:
    return max(0.0, min(end, right) - max(start, left))


def speaker_for_interval(start: float, end: float, turns: list[dict]) -> str | None:
    """Choose the speaker with most overlap, without inventing a name."""
    scores: dict[str, float] = {}
    for turn in turns:
        amount = _overlap(start, end, turn["start"], turn["end"])
        if amount:
            scores[turn["speaker"]] = scores.get(turn["speaker"], 0.0) + amount
    if scores:
        return max(scores, key=scores.get)
    midpoint = (start + end) / 2
    nearest = min(
        turns,
        key=lambda turn: min(abs(midpoint - turn["start"]), abs(midpoint - turn["end"])),
        default=None,
    )
    if nearest and min(abs(midpoint - nearest["start"]), abs(midpoint - nearest["end"])) <= 0.5:
        return nearest["speaker"]
    return None


def merge_words(words: list[dict], turns: list[dict]) -> list[dict]:
    """Join adjacent words by speaker so a speaker change inside an ASR segment survives."""
    utterances: list[dict] = []
    for word in words:
        raw = word["text"].strip()
        if not raw:
            continue
        speaker = speaker_for_interval(word["start"], word["end"], turns)
        if utterances and utterances[-1]["speaker"] == speaker and word["start"] - utterances[-1]["end"] <= 1.5:
            utterances[-1]["end"] = word["end"]
            utterances[-1]["text"] += ("" if raw[0] in ",.!?:;»" else " ") + raw
        else:
            utterances.append({"start": word["start"], "end": word["end"], "speaker": speaker, "text": raw})
    return utterances


def recognize_whisper(wav: Path, model_name: str) -> tuple[list[dict], str]:
    model = load_local_whisper(model_name)
    segments, info = model.transcribe(
        str(wav), language="ru", beam_size=5, word_timestamps=True, vad_filter=True
    )
    words = []
    for segment in segments:
        if segment.words:
            words.extend({"start": float(word.start), "end": float(word.end), "text": word.word} for word in segment.words)
        else:
            words.append({"start": float(segment.start), "end": float(segment.end), "text": segment.text})
    return words, info.language


def transcribe_file(source: Path, output_dir: Path, model_name: str = "small",
                    num_speakers: int | None = None, *, backend: str = "whisper") -> dict:
    """Run both models using local weights prepared before startup."""
    ensure_speaker_model()
    from onnxruntime import disable_telemetry_events

    disable_telemetry_events()
    from diarize import diarize

    output_dir.mkdir(parents=True, exist_ok=True)
    # WAV conversion can exceed the container's small browser tmpfs on long calls.
    with tempfile.TemporaryDirectory(prefix=".meeting-asr-", dir=output_dir) as temp:
        wav = Path(temp) / "audio.wav"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-ac", "1", "-ar", "16000", str(wav)],
            check=True,
            capture_output=True,
            text=True,
        )
        if wav.stat().st_size <= 44:
            raise ValueError("В записи нет аудио")
        if backend == "gigaam":
            from gigaam_asr import recognize_gigaam

            words = recognize_gigaam(wav)
            language, model_name = "und", "gigaam-v4-rnnt"
        elif backend == "whisper":
            words, language = recognize_whisper(wav, model_name)
        else:
            raise ValueError(f"Неизвестная модель распознавания: {backend}")
        diarization = diarize(str(wav), num_speakers=num_speakers) if num_speakers else diarize(str(wav))
        turns = [{"start": float(item.start), "end": float(item.end), "speaker": item.speaker} for item in diarization.segments]
    utterances = merge_words(words, turns)
    speakers = list(dict.fromkeys(turn["speaker"] for turn in turns))
    labels = {speaker: f"Участник {index + 1}" for index, speaker in enumerate(speakers)}
    for utterance in utterances:
        utterance["label"] = labels.get(utterance["speaker"], "Говорящий не определён")
    result = {
        "language": language,
        "model": model_name,
        "num_speakers": len(speakers),
        "speakers": labels,
        "turns": turns,
        "utterances": utterances,
    }
    (output_dir / "transcript.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"[{item['start']:.1f}–{item['end']:.1f}] {item['label']}: {item['text']}" for item in utterances]
    (output_dir / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальная транскрибация и разделение голосов")
    parser.add_argument("audio", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", choices=("whisper", "gigaam"), default=meeting_asr_backend())
    parser.add_argument("--model", default="small")
    parser.add_argument("--speakers", type=int)
    args = parser.parse_args()
    if args.speakers is not None and args.speakers < 1:
        parser.error("--speakers должен быть положительным")
    result = transcribe_file(args.audio, args.output, args.model, args.speakers, backend=args.backend)
    print(f"Готово: {len(result['utterances'])} реплик, {result['num_speakers']} участников. {args.output}")


if __name__ == "__main__":
    main()
