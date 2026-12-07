"""Built-in protocol storage, scoped retrieval and source-based answers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from integration_config import DATA


JOB_ID = re.compile(r"[0-9a-f]{24}\Z")
WORD = re.compile(r"[^\W_]+", re.UNICODE)
TIMED_LINE = re.compile(r"^\[(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\]\s*([^:]+):\s*(.+)$")
STOP = frozenset(
    "кто что где как почему когда какой какая какие какое каких который которая сколько "
    "был была было были есть это для или про мне меня нас вам наш его она они "
    "скажи расскажи найди найти найтись покажи пожалуйста встреча встрече встречах "
    "совещание совещании протокол протоколе говорили обсуждали известно".split()
)
SUFFIXES = tuple(sorted(
    "иями ями ами иями ными ного ному ость остей ение ения ений ением ывая ивая "
    "ами ями ыми ими ого ему ому ею ою ах ях ов ев ей ам ям ом ем им ым ая яя ое ее "
    "ые ие ой ый ий ая яя юю ую ли ла ло а я у ю ы и е о ь".split(), key=len, reverse=True,
))
MAX_PROTOCOL_BYTES = 12_000_000
NO_MATCH = "В доступных протоколах не найдено совпадений по этому запросу."


def event_scope(event):
    if event.get("mailbox_id"):
        return "mailbox:" + event["mailbox_id"]
    if event.get("archive_id"):
        return "personal:" + event["archive_id"]
    return "legacy"


def _word_terms(text):
    for word in WORD.findall(text.casefold().replace("ё", "е")):
        if len(word) < 2 or word in STOP:
            continue
        yield word
        if not word.isalpha():
            continue
        for suffix in SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                yield word[:-len(suffix)]
                break


def _excerpt_parts(text, size=720):
    words = text.split()
    part = []
    length = 0
    for word in words:
        if part and length + len(word) + 1 > size:
            yield " ".join(part)
            part, length = [], 0
        if len(word) > size:
            for offset in range(0, len(word), size):
                yield word[offset:offset + size]
        else:
            part.append(word)
            length += len(word) + 1
    if part:
        yield " ".join(part)


def structured_fragments(result, protocol):
    utterances = (result or {}).get("utterances") or []
    if not utterances:
        utterances = [
            {"start": float(m[1]), "end": float(m[2]), "label": m[3], "text": m[4]}
            for line in protocol.splitlines() if (m := TIMED_LINE.fullmatch(line))
        ]
    if not utterances:
        # Older exports sometimes contain only paragraphs. Exclude heading and metadata.
        excluded = ("#", "Встреча:", "Плановое начало:", "Идентификатор:", "Метки обозначают")
        utterances = [{"text": line} for line in protocol.splitlines() if not line.startswith(excluded)]
    for item in utterances:
        text = str(item.get("text") or "").strip()
        start, end = item.get("start"), item.get("end")
        if not (isinstance(start, (float, int)) and isinstance(end, (float, int))
                and math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
            start, end = None, None
        for part in _excerpt_parts(text):
            yield start, end, str(item.get("label") or "")[:120], part


def export_transcript(event, result, output):
    """Persist a human-readable protocol without the meeting URL or its access code."""
    started = datetime.fromtimestamp(event["start"], timezone.utc).isoformat()
    lines = [
        f"# {event.get('subject') or 'Встреча'}", "", f"Плановое начало: {started}",
        f"Идентификатор: {event['id']}", "",
        "Метки обозначают голоса. Время отсчитывается от начала записи.", "",
    ]
    lines.extend(
        f"[{u['start']:.1f}–{u['end']:.1f}] {u.get('label') or 'Говорящий не определён'}: {u['text']}"
        for u in result["utterances"]
    )
    path = output / f"meeting-{event['id']}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_protocol(path):
    if not path.is_file() or path.stat().st_size > MAX_PROTOCOL_BYTES:
        raise FileNotFoundError(path.name)
    return path.read_text(encoding="utf-8")


class LocalArchive:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv("ARCHIVE_STORE_PATH") or DATA / "archive.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS protocols (
                job_id TEXT PRIMARY KEY, scope TEXT NOT NULL, title TEXT NOT NULL,
                started REAL NOT NULL, content TEXT NOT NULL, digest TEXT NOT NULL)""")
            db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS fragments USING fts5(
                job_id UNINDEXED, scope UNINDEXED, position UNINDEXED, start UNINDEXED,
                end UNINDEXED, label UNINDEXED, text UNINDEXED, title_terms, body_terms,
                tokenize='unicode61')""")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def index(self, event, protocol, result=None):
        job_id = event["id"]
        if not JOB_ID.fullmatch(job_id):
            raise ValueError("Некорректный идентификатор встречи")
        scope = event_scope(event)
        title = str(event.get("subject") or "Встреча")
        started = float(event.get("start") or 0)
        pieces = list(structured_fragments(result, protocol))
        if not pieces:
            raise ValueError("В протоколе нет реплик для индексации")
        encoded = json.dumps([scope, title, started, protocol, pieces], ensure_ascii=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        title_terms = " ".join(_word_terms(title))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT digest FROM protocols WHERE job_id=?", (job_id,)).fetchone()
            if row and row["digest"] == digest:
                return False
            db.execute("DELETE FROM fragments WHERE job_id=?", (job_id,))
            db.execute("""INSERT INTO protocols VALUES(?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET scope=excluded.scope, title=excluded.title,
                started=excluded.started, content=excluded.content, digest=excluded.digest""",
                (job_id, scope, title, started, protocol, digest))
            db.executemany("INSERT INTO fragments VALUES(?,?,?,?,?,?,?,?,?)", (
                (job_id, scope, pos, start, end, label, text, title_terms, " ".join(_word_terms(text)))
                for pos, (start, end, label, text) in enumerate(pieces, 1)
            ))
        return True

    def index_saved(self, event, data_root=DATA):
        job_id = event["id"]
        if not JOB_ID.fullmatch(job_id):
            raise ValueError("Некорректный идентификатор встречи")
        output = data_root / job_id
        path = output / f"meeting-{job_id}.md"
        result = None
        try:
            loaded = json.loads(read_protocol(output / "transcript.json"))
            if isinstance(loaded, dict):
                result = loaded
        except (FileNotFoundError, ValueError):
            pass
        if path.is_file():
            protocol = read_protocol(path)
        elif result and result.get("utterances"):
            protocol = read_protocol(export_transcript(event, result, output))
        else:
            protocol = read_protocol(output / "transcript.txt")
        return self.index(event, protocol, result)

    def read(self, job_id, scope):
        with self.db() as db:
            row = db.execute("SELECT content FROM protocols WHERE job_id=? AND scope=?", (job_id, scope)).fetchone()
        return row["content"] if row else None

    def fragment(self, job_id, scope, position):
        with self.db() as db:
            row = db.execute(
                "SELECT label, start, end, text FROM fragments WHERE job_id=? AND scope=? AND position=?",
                (job_id, scope, position),
            ).fetchone()
        return dict(row) if row else None

    def search(self, query, scopes, limit=8):
        scopes = tuple(dict.fromkeys(scopes))
        terms = tuple(dict.fromkeys(_word_terms(query[:500])))[:24]
        if not scopes or not terms:
            return []
        # Bound parameters, including the FTS expression. Terms contain only letters/digits.
        match = " OR ".join(f'"{term}"' for term in terms)
        placeholders = ",".join("?" for _ in scopes)
        with self.db() as db:
            rows = db.execute(f"""SELECT f.job_id, f.position, f.start, f.end, f.label, f.text,
                f.body_terms, f.title_terms, p.started, p.title
                FROM fragments f JOIN protocols p ON f.job_id=p.job_id
                WHERE fragments MATCH ? AND f.scope IN ({placeholders}) AND p.scope=f.scope
                ORDER BY bm25(fragments,0,0,0,0,0,0,0,0.25,1), p.started DESC LIMIT 240""",
                (match, *scopes)).fetchall()
        scores = []
        for row in rows:
            body = len(set(terms).intersection(row["body_terms"].split()))
            title = len(set(terms).intersection(row["title_terms"].split()))
            if body or title:
                scores.append((body * 3 + title, body, row["started"], row["position"], row))
        # A title match can locate a meeting, but should not add unrelated quotes to a body match.
        if any(entry[1] for entry in scores):
            scores = [entry for entry in scores if entry[1]]
        scores.sort(key=lambda entry: (-entry[0], -entry[1], -entry[2], entry[3]))
        hits = []
        seen = set()
        per_job = {}
        for _, _, _, _, row in scores:
            job_id, excerpt = row["job_id"], row["text"]
            key = job_id, excerpt.casefold()
            if key in seen or per_job.get(job_id, 0) >= 3:
                continue
            seen.add(key)
            per_job[job_id] = per_job.get(job_id, 0) + 1
            hits.append({key: row[key] for key in ("job_id", "position", "start", "end", "label", "text", "started", "title")})
            if len(hits) >= max(1, min(limit, 12)):
                break
        return hits

    def answer(self, query, scopes, limit=8):
        hits = self.search(query, scopes, limit=limit)
        excerpts = [hit["text"] for hit in hits[:3]]
        return {"answer": " ".join(excerpts) if excerpts else NO_MATCH, "sources": hits}
