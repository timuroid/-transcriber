"""Test any registered browser meeting adapter with two guests and local ASR."""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from meeting_services import UnsupportedMeetingUrl, get_adapter
from pipeline import transcribe_file


PROJECT = Path(__file__).resolve().parents[1]


def inspect_audio(path: Path) -> tuple[float, float]:
    check = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-", "-progress", "pipe:1"],
        check=True, capture_output=True, text=True,
    )
    match = re.search(r"max_volume:\s*(-?[0-9.]+) dB", check.stderr)
    times = re.findall(r"^out_time_us=(\d+)$", check.stdout, re.MULTILINE)
    if not match or not times:
        raise RuntimeError("Не удалось измерить длительность и громкость входящей записи")
    return int(times[-1]) / 1_000_000, float(match.group(1))


def main() -> None:
    parser = argparse.ArgumentParser(description="Два гостя: подача WAV, запись полученного звука, локальная транскрибация")
    parser.add_argument("--url", required=True, help="Ссылка поддерживаемого сервиса встреч")
    parser.add_argument("--password", help="Код доступа, указанный отдельно от ссылки")
    parser.add_argument("--audio", required=True, type=Path, help="Локальный тестовый аудиофайл")
    parser.add_argument("--seconds", type=int, default=35, help="Длительность записи, по умолчанию 35 секунд")
    parser.add_argument("--sender-name", default="Тестовый диктор")
    parser.add_argument("--recorder-name", default="Тестовый регистратор")
    parser.add_argument("--speakers", type=int, help="Ожидаемое число голосов в исходном аудио")
    parser.add_argument("--output", type=Path, help="Папка результата (по умолчанию project_files/two-guests/<id>)")
    parser.add_argument("--no-transcribe", action="store_true", help="Только проверить вход и записать звук")
    args = parser.parse_args()
    try:
        adapter = get_adapter(args.url)
    except UnsupportedMeetingUrl as exc:
        parser.error(str(exc))
    if not args.audio.is_file():
        parser.error("Аудиофайл не найден")
    if not 5 <= args.seconds <= 300:
        parser.error("--seconds должен быть от 5 до 300")
    if args.speakers is not None and args.speakers < 1:
        parser.error("--speakers должен быть положительным")
    if args.sender_name == args.recorder_name:
        parser.error("Тестовым участникам нужны разные имена")

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    output = args.output or PROJECT / "project_files" / "two-guests" / run_id
    output.mkdir(parents=True, exist_ok=False)
    wav = output / "fake-microphone.wav"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(args.audio), "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(wav)],
        check=True,
    )
    source_duration, source_peak = inspect_audio(wav)
    print(f"Источник: {source_duration:.1f} с, максимум {source_peak:.1f} dB; запуск {run_id}", flush=True)
    recording = output / "received.webm"
    with sync_playwright() as playwright:
        sender = playwright.chromium.launch_persistent_context(
            user_data_dir=str(output / "sender-profile"), channel="chrome", headless=False,
            viewport={"width": 1200, "height": 800},
            args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", f"--use-file-for-fake-audio-capture={wav}"],
        )
        try:
            receiver = playwright.chromium.launch_persistent_context(
                user_data_dir=str(output / "recorder-profile"), channel="chrome", headless=False,
                viewport={"width": 1200, "height": 800},
                args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
            )
            try:
                adapter.grant_media_permissions(sender, args.url)
                adapter.grant_media_permissions(receiver, args.url)
                adapter.configure_recorder(receiver, args.url)
                speaker_page = sender.new_page()
                recorder_page = receiver.new_page()
                adapter.join_guest(recorder_page, args.url, args.recorder_name, password=args.password)
                print(f"Вошёл: {args.recorder_name}", flush=True)
                adapter.join_guest(speaker_page, args.url, args.sender_name, password=args.password)
                print(f"Вошёл: {args.sender_name}", flush=True)
                adapter.set_microphone(recorder_page, False)
                adapter.wait_for_participant(recorder_page, args.sender_name)
                adapter.wait_for_participant(speaker_page, args.recorder_name)
                tracks = adapter.start_recording(recorder_page)
                print(f"Входящих аудиодорожек: {tracks}; запись начата", flush=True)
                adapter.set_microphone(speaker_page, True)
                print(f"Тестовый WAV передаётся в {adapter.name} как микрофон", flush=True)
                time.sleep(args.seconds)
                data = adapter.stop_recording(recorder_page)
                recording.write_bytes(base64.b64decode(data))
                adapter.set_microphone(speaker_page, False)
                print(f"Звук принят и записан: {recording}", flush=True)
            finally:
                receiver.close()
        finally:
            sender.close()

    duration, peak = inspect_audio(recording)
    report = {
        "service": adapter.id,
        "url": args.url,
        "sender_name": args.sender_name,
        "recorder_name": args.recorder_name,
        "source_audio": str(args.audio.resolve()),
        "source_duration_seconds": source_duration,
        "received_duration_seconds": duration,
        "received_peak_db": peak,
        "recording": str(recording),
        "audio_detected": peak > -50,
    }
    (output / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Получено {duration:.1f} с, максимальная громкость {peak:.1f} dB", flush=True)
    if not report["audio_detected"]:
        raise RuntimeError("Два гостя вошли, но в принятой записи нет слышимого сигнала")
    if not args.no_transcribe:
        result = transcribe_file(recording, output, num_speakers=args.speakers)
        print(f"Расшифровано {len(result['utterances'])} реплик, голосов: {result['num_speakers']}", flush=True)
    print(f"Результат: {output}", flush=True)


if __name__ == "__main__":
    main()
