"""Deterministic fictional protocols for the isolated commission profile."""
from datetime import datetime, timezone
from hashlib import sha256

from job_store import JobStore
from local_archive import LocalArchive
from manual_archive_store import ManualArchiveStore
from service_profile import DEMO_OWNER


MEETINGS = (
    ('Плановое обслуживание участка', (
        (12, 18, 'Участник 1', 'Замену футеровки запланировали на июль.'),
        (27, 34, 'Участник 2', 'Закупку материалов начнём в июне. Список позиций подготовит инженер участка.'),
        (48, 55, 'Участник 3', 'График остановки участка представим на следующем совещании.'),
    )),
    ('Демонстрация цифрового журнала', (
        (8, 13, 'Участник 1', 'Пилот цифрового журнала запускаем на втором участке 15 декабря.'),
        (24, 30, 'Участник 2', 'В пилоте сравним полноту записей и время заполнения сменного журнала.'),
        (40, 49, 'Участник 3', 'Через две недели обсудим результаты пилота с начальниками смен.'),
    )),
    ('Проверка учёта материалов', (
        (10, 16, 'Участник 1', 'Инвентаризацию перенесли на 3 декабря.'),
        (22, 31, 'Участник 2', 'Остатки по складу сверит группа снабжения.'),
    )),
)


def seed_demo():
    destination = ManualArchiveStore().ensure(DEMO_OWNER, 'local:commission')
    jobs = JobStore()
    archive = LocalArchive()
    start = datetime(2026, 11, 20, 8, tzinfo=timezone.utc).timestamp()
    for day, (subject, quotes) in enumerate(MEETINGS):
        key = sha256(('commission-demo:' + subject).encode()).hexdigest()[:24]
        event = {'id': key, 'uid': key, 'source': 'manual', 'subject': subject,
                 'start': start + day * 86400, 'end': start + day * 86400 + 1800,
                 'cancelled': False, 'archive_id': DEMO_OWNER,
                 'project_id': destination['project_id'], 'url': None}
        content = '\n'.join([
            f'# {subject}', '', 'Демонстрационный протокол. Все сведения вымышлены.', '',
            *(f'[{left}–{right}] {speaker}: {text}' for left, right, speaker, text in quotes),
        ])
        jobs.upsert(event)
        archive.index(event, content)
        jobs.update(key, 'indexed', document_id=key)
