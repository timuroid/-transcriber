# Установка и развёртывание

## Серверная сборка

Для отдельного Linux-узла используются контейнеры и профили из `deployment/`. Старт и диагностика описаны в [серверном регламенте](08-server-release.md).

## Нативный запуск и модельные файлы

Python 3.12 с SQLite FTS5, FFmpeg, Google Chrome или браузер Chromium из дистрибутива Playwright. Серверный режим требует доступ к Exchange и гостевым HTTPS/WebRTC адресам площадок, достаточный диск для WebM и пользователей ОС с доступом к каталогу данных.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r code/requirements.txt
umask 077
test -e .env || cp .env.example .env
chmod 600 .env
```

Для нативного запуска загрузите проверенную GigaAM-v4 командой `./deployment/fetch-model.sh gigaam "$HOME/.cache/meeting-transcriber"` и установите `ASR_BACKEND=gigaam` в `.env`. Другой каталог четырёх файлов можно указать в `GIGAAM_MODEL_DIR`. Для возврата к Whisper при записи встреч задайте `ASR_BACKEND=whisper` и `ASR_MODEL`. Установите WeSpeaker ONNX в `~/.wespeaker/en/model.onnx` для пользователя запуска. При отсутствии необходимых весов обработчик останавливается с диагностикой и сохраняет аудио.

## Запуск, проверка и защита

Задайте `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `EXCHANGE_URL` и при необходимости `MEETING_DATA_DIR`. Оставьте legacy-опрос выключенным для управляемых ящиков. Для работы без окон используйте `MEETING_HEADLESS=true`, для профильного фонового входа Webex — `MEETING_WEBEX_HEADLESS=true`. Пустой `MEETING_BROWSER_CHANNEL` выбирает браузер Playwright. Для Chrome сохраните `chrome`.

```bash
.venv/bin/python code/integration.py reindex
.venv/bin/python code/service.py
curl --fail http://127.0.0.1:8784/health
```

На Mac можно установить пользовательский LaunchAgent командой `.venv/bin/python code/launch_agent.py install`. Лог расположен в `~/Library/Logs/dion-meetings.log`. На Linux используйте пользовательский systemd unit с `WorkingDirectory` проекта, абсолютным `ExecStart` и `UMask=0077`. Панель оставьте на loopback. Для командного доступа необходимы внутренний HTTPS reverse proxy, ограничение по корпоративной сети и `ADMIN_SECURE_COOKIE=true` в конфигурации при HTTPS-проксировании.

## Резервирование и восстановление

В согласованное окно остановите обработку и сохраните весь каталог данных, включая ключ ящиков и оригинальные записи. Храните закрытую конфигурацию и веса отдельно. При восстановлении запустите `reindex`, проверьте `missing/errors`, затем проверьте вход, поиск и открытие источника. Восстановление одного готового, ошибочного или прерванного задания из уже сохранённого текста — `code/integration.py reindex --job ID`. При наличии только WebM сначала используйте `code/pipeline.py ... --output ...` локально, затем повторите индексацию.

До развертывания на другом узле подтвердите гостевой вход, запись на каждой используемой площадке и ресурсный профиль работы под целевой нагрузкой.
