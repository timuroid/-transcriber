# Код

- `server.py` — страница записи и локальный HTTP API на `127.0.0.1`.
- `app.js`, `index.html`, `style.css` — управление открытием встречи, выбором вкладки и записью.
- `pipeline.py` — FFmpeg → faster-whisper → diarize → текст и JSON.
- `join.py` — запуск по команде, гостевой вход и открытие страницы записи в одном Chrome.
- `requirements.txt` — проверенные версии Python-зависимостей.

- `service.py` — совместный запуск компонентов и остановка собственных процессов.
- `calendar_source.py`, `integration.py`, `job_store.py` — EWS, календарь и устойчивые задания.
- `meeting_job.py` — автоматическая запись экземпляра и публикация протокола.
- `local_archive.py` — встроенный индекс SQLite FTS5, поиск и ответы с цитатами.
- `create_test_meeting.py`, `test_participant.py` — повторяемые интеграционные проверки.
