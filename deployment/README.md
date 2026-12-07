# Транскрибатор встреч

Для запуска на Linux понадобятся Docker Engine, Docker Compose v2, curl и openssl. Выполняйте команды из корня репозитория.

## Продемонстрировать комиссии

```bash
./deployment/stack.sh commission init
./deployment/stack.sh commission up -d --build --wait
curl --fail http://127.0.0.1:18784/health
```

На узле откройте http://127.0.0.1:18784. Логин `commission`. Пароль генерируется при первом запуске и хранится в `deployment/private/commission.password`. Задайте вопрос «Когда запланировали замену футеровки?» и откройте источник с меткой 00:00:12. Стенд содержит три вымышленные встречи и работает в режиме чтения.

Для просмотра с другого компьютера укажите внутреннее DNS-имя, настройте HTTPS и ограничьте вход корпоративной сетью. Пример прокси — в `deployment/nginx.example.conf`. Для профиля включите `ADMIN_SECURE_COOKIE=true` в `deployment/.env.commission` и примените `./deployment/stack.sh commission up -d --wait`.

## Развернуть рабочий экземпляр

Загрузите модель WeSpeaker и проверьте контрольную сумму.

```bash
mkdir -p models/wespeaker
curl --fail --location --output models/wespeaker/model.onnx \
  https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx
printf '%s  %s\n' \
  7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068 \
  models/wespeaker/model.onnx | sha256sum -c -
```

```bash
./deployment/stack.sh production init
# При работе с почтой укажите EXCHANGE_URL в deployment/.env.production.
./deployment/stack.sh production up -d --build --wait
curl --fail http://127.0.0.1:18785/health
```

Логин администратора по умолчанию `dion-admin`. Пароль — в `deployment/private/production.password`. Рабочий и демонстрационный профили используют разные тома. Протоколы, почта и учётные записи действующего сервиса в комплект не входят.

Первый `production up` скачивает GigaAM-v4 RNN-T с CDN Сбера. При выбранном `ASR_BACKEND=whisper` загружается Whisper с Hugging Face. Сценарий проверяет SHA-256 файлов перед первым и последующими запусками. GigaAM распознаёт записи на сервере. Для возврата к Whisper при расшифровке встреч укажите `ASR_BACKEND=whisper` в `deployment/.env.production`.

При подготовке закрытого контура можно заранее выполнить `./deployment/fetch-model.sh gigaam` или `./deployment/fetch-model.sh whisper` для выбранной модели на машине с интернетом и перенести каталог `models` с WeSpeaker на сервер. В `deployment/.env.production` можно указать внешний `MODELS_HOST_DIR`.

Первичная сборка использует источники базовых образов и пакетов. Для контура без доступа к ним заранее соберите образы нужной архитектуры и перенесите через утверждённый реестр или `docker save` и `docker load`. Затем используйте `up -d --no-build --wait`.

## Проверить поставку

Для проверки модели положите контрольную WAV-дорожку с тремя дикторами в `fixtures/three-voices.wav` и запустите проверку на узле с собранным образом.

```bash
./deployment/smoke.sh
```

Сценарий выполняет тесты и расшифровку контрольной записи с заданным числом голосов в контейнере без сети. Резервное копирование и восстановление описаны в [серверном регламенте](../docs/Tech/08-server-release.md).
