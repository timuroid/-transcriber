"""Start the local recorder and join a supported room as a browser guest."""

from __future__ import annotations

import argparse
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import TimeoutError as BrowserTimeout, sync_playwright

from meeting_services import UnsupportedMeetingUrl, get_adapter
from server import Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Открыть поддерживаемую встречу и локальную страницу записи")
    parser.add_argument("--url", required=True, help="Ссылка поддерживаемого сервиса встреч")
    parser.add_argument("--guest-name", default="Бот транскрибации")
    parser.add_argument("--password", help="Код доступа, указанный отдельно от ссылки")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        adapter = get_adapter(args.url)
    except UnsupportedMeetingUrl as exc:
        parser.error(str(exc))

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = Path(__file__).resolve().parents[1] / "project_files" / "chrome-profiles" / f"{adapter.id}-{uuid.uuid4().hex[:8]}"
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile), channel="chrome", headless=False, viewport={"width": 1200, "height": 800},
            args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
        )
        adapter.grant_media_permissions(context, args.url)
        meeting = context.new_page()
        try:
            adapter.join_guest(meeting, args.url, args.guest_name, password=args.password)
            print(f"Вход в {adapter.name} выполнен.", flush=True)
        except BrowserTimeout:
            print(f"Автоматический вход в {adapter.name} не завершился. Проверьте вкладку вручную.", flush=True)

        recorder = context.new_page()
        recorder.goto(f"http://127.0.0.1:{args.port}/")
        recorder.get_by_role("textbox", name="Ссылка на встречу").fill(args.url)
        meeting.bring_to_front()
        print(f"Страница локальной записи: http://127.0.0.1:{args.port}/", flush=True)
        print("Для записи выберите вкладку встречи и передачу звука. Ctrl+C завершит сервис.", flush=True)
        try:
            while context.pages:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        try:
            context.close()
        except Exception:
            pass  # Ctrl+C can close the Playwright driver before the browser context.
    server.shutdown()


if __name__ == "__main__":
    main()
