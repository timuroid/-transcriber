"""Authenticated, loopback-only operator console for connected Exchange mailboxes."""
import asyncio
import hmac
import html
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from exchangelib import EWSDateTime
import uvicorn
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.middleware import Middleware
from integration_config import PROJECT, DATA
from mailbox_store import MailboxStore, EMAIL
from manual_archive_store import ManualArchiveStore
from calendar_source import connect
from local_archive import JOB_ID, LocalArchive, event_scope, read_protocol
from job_store import JobStore
from user_store import UserStore, BUILTIN_ADMIN
from settings_store import SettingsStore
from meeting_services import get_adapter, UnsupportedMeetingUrl
from service_profile import DEMO_USER, commission, ews_endpoint, login_password, profile

SESSIONS = {}
FAILED = {}
MAILBOX_PROVISIONING = threading.Lock()
DEFAULT_EWS_URL = 'https://mail.example.com/EWS/Exchange.asmx'
STYLE = (PROJECT/'code/admin.css').read_text()
SCRIPT = (PROJECT/'code/admin.js').read_text()
MOSCOW = ZoneInfo('Europe/Moscow')
AUTH_WORKERS = asyncio.Semaphore(4)
STATE = {'scheduled':'Запланирована','joining':'Подключение','recording':'Идёт запись',
         'transcribing':'Расшифровка','uploading':'Загрузка','indexing':'Индексация',
         'indexed':'Готово','cancelled':'Отменена','missed':'Пропущена',
         'empty':'Нет звука','error':'Ошибка','interrupted':'Прервана',
         'missing_link':'Нет поддерживаемой ссылки','rejected':'Отклонена'}


def e(value):
    return html.escape(str(value or ''), quote=True)


def when(timestamp):
    return datetime.fromtimestamp(timestamp,MOSCOW).strftime('%d.%m.%Y, %H:%M') if timestamp else '—'


def shell(title, body, session=None):
    users_link = '<a href="/users">Пользователи</a>' if session and session['role']=='admin' else ''
    settings_link = '<a href="/settings">Настройки</a>' if session and session['role']=='admin' else ''
    demo = commission()
    subtitle = 'Демонстрация для комиссии' if demo else ('Администрирование' if session and session['role']=='admin' else 'Мои встречи')
    mailbox_link = '' if demo else '<a href="/mailboxes">Ящики</a>'
    navigation = '' if not session else '''<nav class="nav" aria-label="Разделы">
      <a href="/" class="brand"><span class="brand-mark"></span><span>Архив встреч<small>'''+subtitle+'''</small></span></a>
      <div class="nav-links"><a href="/">Встречи</a>'''+mailbox_link+users_link+'''<a href="/search">Поиск по протоколам</a>'''+settings_link+'''</div>
      <button class="info-button" type="button" data-modal-open="info-dialog" aria-label="Как это работает" title="Как это работает"><span class="info-glyph" aria-hidden="true">i</span></button>
      <form method="post" action="/logout"><input type="hidden" name="csrf" value="'''+e(session['csrf'])+'''"><button class="nav-exit" type="submit">Выйти</button></form>
    </nav>'''
    info = '' if not session else '''<dialog id="info-dialog" class="info-dialog" aria-labelledby="info-title">
      <div class="dialog-head"><h2 id="info-title">Как это работает</h2><form method="dialog"><button class="dialog-close" aria-label="Закрыть справку">×</button></form></div>
      <ol><li>Приглашения из почты появляются в списке после проверки Exchange примерно раз в минуту. Встречу можно добавить и по ссылке без почты.</li>
      <li>Если встреча не отклонена, а подключённый ящик включён, бот входит за пять минут до начала.</li>
      <li>Звук и расшифровка обрабатываются локально. Готовый текст сохраняется в архиве ящика или личном архиве ручных встреч.</li>
      <li>В разделе «Поиск по протоколам» можно задать вопрос и открыть найденные цитаты.</li></ol>
      <p class="small muted">Письмо без времени встречи или повторяющаяся серия пока не планируются автоматически.</p>
      <form method="dialog"><button class="button secondary" autofocus>Понятно</button></form></dialog>'''
    if session and demo:
        info = '''<dialog id="info-dialog" class="info-dialog" aria-labelledby="info-title">
          <div class="dialog-head"><h2 id="info-title">Демонстрация</h2></div>
          <p>Откройте готовый протокол или найдите конкретную цитату по ключевым словам. Все сведения вымышлены.</p>
          <form method="dialog"><button class="button secondary" autofocus>Закрыть</button></form></dialog>'''
    return HTMLResponse(f'''<!doctype html><html lang="ru"><head><meta charset="utf-8">
      <meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} — Архив встреч</title>
      <link rel="stylesheet" href="/admin.css"><script src="/admin.js" defer></script></head><body>{navigation}<main class="{'login-main' if not session else 'main'}">{body}</main>{info}</body></html>''',
      headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",'X-Content-Type-Options':'nosniff'})


def session_for(request):
    token = request.cookies.get('dion_admin')
    session = SESSIONS.get(token)
    if not session or session['expires']<time.time():
        SESSIONS.pop(token,None)
        return None
    return session


def require(request, admin=False):
    session=session_for(request)
    if session is None:
        return None,RedirectResponse('/login',status_code=303)
    if admin and session['role']!='admin':
        return None,Response(status_code=403)
    return session,None


def accessible_mailboxes(session):
    if commission():
        return []
    mailboxes=MailboxStore().list()
    return mailboxes if session['role']=='admin' else [m for m in mailboxes if m['owner_id']==session['user_id']]


def accessible_mailbox(session, mailbox_id):
    mailbox=MailboxStore().get(mailbox_id)
    if session['role']!='admin' and mailbox['owner_id']!=session['user_id']:
        raise KeyError(mailbox_id)
    return mailbox


def accessible_manual_archives(session):
    archives=ManualArchiveStore().list()
    return archives if session['role']=='admin' else [a for a in archives if a['owner_id']==session['user_id']]


def accessible_job_destination(session, job):
    event=job['event']
    if event.get('mailbox_id'):
        mailbox=accessible_mailbox(session,event['mailbox_id'])
        return event_scope(event),mailbox['email']
    owner_id=event.get('archive_id')
    if not owner_id and session['role']=='admin':
        return 'legacy','Исторический архив'
    if not owner_id or (session['role']!='admin' and owner_id!=session['user_id']):
        raise KeyError(job['id'])
    archive=ManualArchiveStore().get(owner_id)
    if archive['project_id']!=event.get('project_id'):
        raise KeyError(job['id'])
    return event_scope(event),f'Ручной архив · {UserStore().get(owner_id)["login"]}'


async def form_with_csrf(request,session):
    form=await request.form()
    if not hmac.compare_digest(str(form.get('csrf','')),session['csrf']):
        return None
    return form


def problem(message):
    return f'<div class="notice error" role="alert">{e(message)}</div>'


async def health(request):
    return JSONResponse({'status':'ready','service':'admin'})


async def stylesheet(request):
    return Response(STYLE,media_type='text/css',headers={'Cache-Control':'no-store'})


async def script(request):
    return Response(SCRIPT,media_type='text/javascript',headers={'Cache-Control':'no-store'})


async def favicon(request):
    return Response('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" rx="9" fill="#ff3c00"/><path d="M11 24h26M24 11v26" stroke="white" stroke-width="5"/></svg>',media_type='image/svg+xml')


async def login_page(request):
    if session_for(request):return RedirectResponse('/',status_code=303)
    return login_form()


def login_form(error=''):
    subtitle = 'Демонстрационные протоколы для комиссии.' if commission() else 'Управление встречами, почтовыми ящиками и протоколами.'
    return shell('Вход',f'''<section class="login-panel">
      <span class="brand-mark large"></span><p class="brand-title">Архив встреч</p>
      <h1>Вход в панель</h1><p class="muted">{subtitle}</p>
      {problem(error) if error else ''}
      <form method="post" action="/login" class="form-stack">
        <label>Логин<input name="username" autocomplete="username" required autofocus></label>
        <label>Пароль<input name="password" type="password" autocomplete="current-password" required></label>
        <button class="button primary" type="submit">Войти</button></form>
      </section>''')


def verify_login(login_name, submitted):
    if not login_name or len(login_name) > 64 or not submitted or len(submitted) > 1024:
        return None
    password = login_password()
    builtin = DEMO_USER if commission() else UserStore.builtin()
    if (password and hmac.compare_digest(login_name.encode(), builtin['login'].encode())
            and hmac.compare_digest(submitted.encode(), password.encode())):
        return builtin
    if not commission():
        return UserStore().authenticate(login_name, submitted)
    return None


async def login(request):
    now = time.time()
    ip = request.client.host if request.client else 'local'
    form = await request.form(max_files=0, max_fields=8)
    login_name = str(form.get('username', ''))
    submitted = str(form.get('password', ''))
    key = (ip, login_name[:64].lower())
    attempts = [t for t in FAILED.get(key, []) if now - t < 300]
    if len(attempts) >= 5:
        return login_form('Слишком много попыток. Повторите через пять минут.')
    if len(FAILED) >= 4096 and key not in FAILED:
        for address, dates in list(FAILED.items()):
            if not dates or now - dates[-1] >= 300:
                FAILED.pop(address, None)
        if len(FAILED) >= 4096:
            return login_form('Слишком много попыток. Повторите через пять минут.')
    FAILED[key] = attempts + [now]
    async with AUTH_WORKERS:
        user = await asyncio.to_thread(verify_login, login_name, submitted)
    if not user:
        return login_form('Неверный логин или пароль.')
    FAILED.pop(key, None)
    SESSIONS.pop(request.cookies.get('dion_admin'), None)
    if len(SESSIONS) >= 4096:
        for token, record in list(SESSIONS.items()):
            if record['expires'] <= now:
                SESSIONS.pop(token, None)
        if len(SESSIONS) >= 4096:
            SESSIONS.pop(next(iter(SESSIONS)))
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = {'csrf': secrets.token_urlsafe(32), 'expires': now + 3600,
                       'user_id': user['id'], 'role': user['role'], 'display_name': user['display_name']}
    response=RedirectResponse('/',status_code=303)
    response.set_cookie('dion_admin', token, httponly=True, samesite='strict',
                        secure=os.getenv('ADMIN_SECURE_COOKIE','false').lower()=='true',
                        max_age=3600, path='/')
    return response


async def logout(request):
    session,redirect=require(request)
    if redirect:return redirect
    if await form_with_csrf(request,session) is None:return Response(status_code=403)
    SESSIONS.pop(request.cookies.get('dion_admin'),None)
    response=RedirectResponse('/login',status_code=303)
    response.delete_cookie('dion_admin',path='/')
    return response


def mailbox_rows(mailboxes,jobs):
    if not mailboxes:
        return '''<div class="empty"><h3>Пока нет подключённых ящиков</h3>
          <p>Подключите корпоративную почту, чтобы получать приглашения на встречи.</p></div>'''
    rows=[]
    for item in mailboxes:
        own=[j for j in jobs if j['event'].get('mailbox_id')==item['id']]
        without_link=sum(j['state']=='missing_link' for j in own)
        warning=f' · {without_link} без поддерживаемой ссылки' if without_link else ''
        state=('Приостановлен' if not item['enabled'] else 'Ошибка подключения' if item['last_error'] else 'Работает' if item['last_sync'] else 'Ожидает проверки')
        tone='off' if not item['enabled'] else 'bad' if item['last_error'] else 'ok' if item['last_sync'] else 'wait'
        rows.append(f'''<a class="mail-row" href="/mailboxes/{e(item['id'])}">
          <span class="mail-avatar">{e(item['email'][0].upper())}</span>
          <span class="mail-name"><strong>{e(item['email'])}</strong><small>Папка: Встречи · {e(item['email'])}{e(warning)}</small></span>
          <span class="pill {tone}">{state}</span><span class="mail-count">{len(own)} встреч</span><span class="row-arrow" aria-hidden="true">›</span></a>''')
    return ''.join(rows)


def transcript_available(job):
    return bool(job.get('document_id') or (DATA/job['id']/f"meeting-{job['id']}.md").is_file())


def meeting_link(url):
    if not url:
        return '<small class="meeting-url">Ссылка на созвон: не найдена</small>'
    visible=e(url)
    try:
        get_adapter(url)
    except UnsupportedMeetingUrl:
        address=visible
    else:
        address=f'<a href="{visible}" target="_blank" rel="noopener noreferrer">{visible}</a>'
    return f'<small class="meeting-url">Ссылка на созвон: {address}</small>'


def filtered_jobs(jobs, mailboxes, archives, params):
    visible={mailbox['id'] for mailbox in mailboxes}
    visible_archives={archive['owner_id'] for archive in archives}
    result=[job for job in jobs if job['event'].get('mailbox_id') in visible
            or job['event'].get('archive_id') in visible_archives]
    mailbox_id=params.get('mailbox','')
    state=params.get('state','')
    source=params.get('source','')
    query=params.get('q','').strip().casefold()[:120]
    now=time.time()
    if mailbox_id:
        if mailbox_id.startswith('manual:'):
            result=[job for job in result if job['event'].get('archive_id')==mailbox_id.removeprefix('manual:')]
        else:result=[job for job in result if job['event'].get('mailbox_id')==mailbox_id]
    if params.get('hide_past')=='1':
        result=[job for job in result if (job['event'].get('end') or job['event'].get('start') or 0)>now]
    if state=='upcoming':result=[job for job in result if (job['event'].get('end') or 0)>now and job['state'] in {'scheduled','joining','recording','missing_link','rejected'}]
    elif state=='ready':result=[job for job in result if transcript_available(job)]
    elif state=='attention':result=[job for job in result if job['state'] in {'missing_link','empty','error','interrupted'}]
    elif state=='rejected':result=[job for job in result if job['decision']=='rejected']
    if source in {'mail','calendar','manual'}:result=[job for job in result if job['event'].get('source')==source]
    if query:result=[job for job in result if query in (job['event'].get('subject') or '').casefold()]
    return sorted(result,key=lambda job:(job['event'].get('start') or 0,job['id']),reverse=True)


def select_options(items, selected):
    return ''.join(f'<option value="{e(value)}" {"selected" if value==selected else ""}>{e(label)}</option>' for value,label in items)


def meeting_filter_query(params):
    return urlencode({key:params[key] for key in ('q','mailbox','state','source','hide_past') if params.get(key)})


async def dashboard(request,error='',values=None):
    session,redirect=require(request)
    if redirect:return redirect
    values=values or {}
    mailboxes=accessible_mailboxes(session);archives=accessible_manual_archives(session)
    jobs=filtered_jobs(JobStore().list(),mailboxes,archives,request.query_params)
    users={user['id']:user for user in UserStore().list()}
    mailbox_options=[('', 'Все архивы и ящики')]+[(box['id'],box['email']) for box in mailboxes]
    mailbox_options += [('manual:'+archive['owner_id'],f'Ручной архив · {users[archive["owner_id"]]["login"]}')
                        for archive in archives if archive['owner_id'] in users]
    filter_form=f'''<form class="filters" method="get" action="/" aria-label="Фильтры встреч">
      <label>Поиск по названию<input name="q" value="{e(request.query_params.get('q',''))}" placeholder="Название встречи"></label>
      <label>Архив или ящик<select name="mailbox">{select_options(mailbox_options,request.query_params.get('mailbox',''))}</select></label>
      <label>Состояние<select name="state">{select_options([('', 'Все'),('upcoming','Предстоящие'),('ready','С текстом'),('attention','Требуют внимания'),('rejected','Отклонённые')],request.query_params.get('state',''))}</select></label>
      <label>Источник<select name="source">{select_options([('', 'Все'),('mail','Из почты'),('calendar','Из календаря'),('manual','Добавлены вручную')],request.query_params.get('source',''))}</select></label>
      <label class="filter-check"><input type="checkbox" name="hide_past" value="1" {'checked' if request.query_params.get('hide_past')=='1' else ''}>Не показывать прошедшие</label>
      <div class="filter-actions"><button class="button secondary">Показать</button><a href="/">Сбросить</a></div></form>'''
    rows=[]
    by_id={box['id']:box for box in mailboxes}
    for job in jobs:
        event=job['event'];box=by_id.get(event.get('mailbox_id'))
        destination=box['email'] if box else f'Ручной архив · {users[event["archive_id"]]["login"]}'
        state=STATE.get(job['state'],job['state'])
        tone='ok' if transcript_available(job) else 'bad' if job['state'] in {'error','missing_link'} else 'off' if job['state'] in {'cancelled','missed','rejected'} else 'wait'
        transcript=f'<a class="text-link" href="/meetings/{e(job["id"])}/transcript">Открыть текст</a>' if transcript_available(job) else ''
        choice='accepted' if job['decision']=='rejected' else 'rejected'
        actionable=job['state'] in {'joining','recording'} or (job['state'] in {'scheduled','missing_link','rejected'} and (event.get('end') or 0)>time.time())
        query=meeting_filter_query(request.query_params)
        action=f'''<form method="post" action="/meetings/{e(job['id'])}/decision{'?'+e(query) if query else ''}"><input type="hidden" name="csrf" value="{e(session['csrf'])}">
          <input type="hidden" name="decision" value="{choice}"><button class="button secondary" type="submit">{'Принять' if choice=='accepted' else 'Отклонить'}</button></form>''' if actionable else ''
        mailbox_link=f'<a href="/mailboxes/{e(box["id"])}">К ящику</a>' if box and len(mailboxes)>1 else ''
        rows.append(f'''<div class="meeting-row" id="meeting-{e(job['id'])}"><div class="meeting-main"><strong>{e(event.get('subject') or 'Встреча')}</strong>
          <small>{when(event.get('start'))} · {e(destination)} · {e({'manual':'Вручную','calendar':'Из календаря','mail':'Из почты'}.get(event.get('source'),'Из календаря'))}</small>
          {meeting_link(event.get('url'))}
          <span class="pill {tone}">{e(state)}</span></div><div class="row-actions">{transcript}{mailbox_link}{action}</div></div>''')
    manual_action='<button class="button primary" type="button" data-modal-open="manual-dialog">Пригласить бота</button>'
    start_default=datetime.now(MOSCOW)+timedelta(minutes=10)
    end_default=start_default+timedelta(hours=1)
    mailbox_choices=select_options([('', 'Личный архив · без почты')]+[(box['id'],box['email']) for box in mailboxes],values.get('mailbox_id',''))
    manual_dialog=f'''<dialog id="manual-dialog" class="form-dialog" aria-labelledby="manual-title" {'data-auto-open' if error else ''}>
      <div class="dialog-head"><div><p class="context">Ручное приглашение</p><h2 id="manual-title">Пригласить бота</h2></div>
      <form method="dialog"><button class="dialog-close" aria-label="Закрыть окно">×</button></form></div>
      <p class="muted">Встречу можно добавить по ссылке без почты или сохранить в архиве подключённого ящика. Приглашения из почты появляются автоматически. Время укажите по Москве.</p>
      {problem(error) if error else ''}<form method="post" action="/meetings/manual" class="mail-form"><input type="hidden" name="csrf" value="{e(session['csrf'])}">
      <label>Сохранить протокол в<select name="mailbox_id">{mailbox_choices}</select></label>
      <label>Название встречи<input name="subject" value="{e(values.get('subject',''))}" maxlength="120" required></label>
      <label class="full-width">Ссылка на встречу<input name="url" type="url" value="{e(values.get('url',''))}" placeholder="https://…" required>
      <small>DION, Webex, Zoom или Яндекс Телемост. Укажите ссылку из приглашения целиком.</small></label>
      <label class="full-width">Код доступа, если он указан отдельно<input name="meeting_password" type="password" autocomplete="off" maxlength="256">
      <small>Если код уже встроен в ссылку, оставьте поле пустым.</small></label>
      <label>Начало, Москва<input name="start" type="datetime-local" value="{e(values.get('start',start_default.strftime('%Y-%m-%dT%H:%M')))}" required></label>
      <label>Окончание, Москва<input name="end" type="datetime-local" value="{e(values.get('end',end_default.strftime('%Y-%m-%dT%H:%M')))}" required></label>
      <div class="form-footer"><button class="button primary" type="submit">Добавить встречу</button></div></form></dialog>'''
    context = 'Управление записями'
    if commission():
        manual_action, manual_dialog = '', ''
        context = 'Демонстрационные протоколы'
    body=f'''<header class="page-head"><div><p class="context">{context}</p><h1>Все встречи</h1></div>{manual_action}</header>
      <section class="surface"><div class="surface-head"><h2>Список встреч</h2><span>{len(jobs)} по фильтрам</span></div>
      {filter_form}{''.join(rows) if rows else '<div class="empty"><h3>Встреч пока нет</h3><p>Измените фильтры или пригласите бота по ссылке.</p></div>'}</section>{manual_dialog}'''
    return shell('Все встречи',body,session)


async def mailboxes_page(request, error='', values=None):
    session,redirect=require(request)
    if redirect:return redirect
    values=values or {}
    mailboxes=accessible_mailboxes(session)
    body=f'''<header class="page-head"><div><p class="context">Почта и архивы</p><h1>Ящики</h1>
      <p class="muted">Состояние подключений и отдельные архивы встреч.</p></div>
      <button class="button primary" type="button" data-modal-open="connect-mailbox-dialog">Подключить ящик</button></header>
      <section class="surface"><div class="surface-head"><h2>Подключённые ящики</h2><span>{len(mailboxes)} всего</span></div>
      {mailbox_rows(mailboxes,JobStore().list())}</section>
      <dialog id="connect-mailbox-dialog" class="form-dialog" aria-labelledby="connect-mailbox-title" {'data-auto-open' if error else ''}>
        <div class="dialog-head"><h2 id="connect-mailbox-title">Подключить ящик</h2>
        <form method="dialog"><button class="dialog-close" aria-label="Закрыть окно">×</button></form></div>
        <p class="muted">Приглашения из корпоративной почты будут появляться в списке встреч автоматически.</p>
        {problem(error) if error else ''}
        <form method="post" action="/mailboxes" class="mail-form" data-connect-mailbox>
          <input type="hidden" name="csrf" value="{e(session['csrf'])}">
          <label>Адрес почты<input name="email" type="email" value="{e(values.get('email',''))}" required></label>
          <label>Доменный логин<input name="username" value="{e(values.get('username',''))}" required></label>
          <label class="full-width">Пароль почты<input name="password" type="password" autocomplete="new-password" required></label>
          <div class="form-footer"><button class="button primary" type="submit">Проверить и подключить</button></div>
        </form>
      </dialog>'''
    return shell('Ящики',body,session)


def validate_connection(values):
    account=connect(values)
    since=EWSDateTime.from_datetime(datetime.now(timezone.utc)-timedelta(days=1))
    list(account.inbox.filter(datetime_received__gte=since).only('subject')[:1])


def create_mailbox(email,username,password,ews_url,owner_id=BUILTIN_ADMIN):
    email, username, ews_url = email.strip().lower(), username.strip(), ews_url.strip()
    if not EMAIL.fullmatch(email):raise ValueError('Укажите корректный адрес почты')
    if not username or not password or not ews_url.startswith('https://'):
        raise ValueError('Укажите доменный логин, пароль и HTTPS-адрес EWS')
    values={'email':email,'username':username,'password':password,'ews_url':ews_url}
    UserStore().get(owner_id)
    validate_connection(values)
    with MAILBOX_PROVISIONING:
        store = MailboxStore()
        if store.has_email(email):
            raise sqlite3.IntegrityError('Mailbox already connected')
        project_id = 'local:' + secrets.token_hex(16)
        return store.add(project_id=project_id,owner_id=owner_id,**values)


async def add_mailbox(request):
    managed_owner = request.path_params.get('user_id')
    session,redirect=require(request,admin=managed_owner is not None)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    owner_id = managed_owner or session['user_id']
    if form.get('owner_id') not in (None, owner_id):
        return Response(status_code=400)
    values = {key: str(form.get(key,'')) for key in ('email','username')}
    try:
        if profile() == 'production':
            ews_url = ews_endpoint()
        elif managed_owner is None:
            ews_url = os.getenv('EXCHANGE_URL') or DEFAULT_EWS_URL
        else:
            ews_url = values['ews_url'] = str(form.get('ews_url', ''))
        mailbox = await asyncio.to_thread(
            create_mailbox, values['email'], values['username'], str(form.get('password','')), ews_url, owner_id,
        )
    except ValueError as exc:
        message=str(exc)
    except sqlite3.IntegrityError:
        message='Этот адрес уже подключён. Если ящик не отображается в списке, обратитесь к администратору.'
    except KeyError:
        message='Указанный пользователь не найден.'
    except Exception:
        message='Не удалось подключить ящик. Проверьте доступ к Exchange и повторите.'
    else:
        location = '/users/'+owner_id if managed_owner is not None else '/mailboxes/'+mailbox['id']
        return RedirectResponse(location,status_code=303)
    if managed_owner is not None:
        return await user_page(request,error=message,values=values,owner_id=owner_id)
    return await mailboxes_page(request,error=message,values=values)


def meeting_rows(jobs,session,mailbox_id):
    if not jobs:return '<div class="empty"><h3>Встреч пока нет</h3><p>Когда на этот адрес придёт приглашение, оно появится здесь — даже без ссылки DION.</p></div>'
    rows=[]
    now=time.time()
    jobs=sorted(jobs,key=lambda j:(0,j['event']['start']) if (j['event'].get('start') or 0)>=now
                else (1,-(j['event'].get('start') or 0)))
    for job in jobs:
        event=job['event'];state=STATE.get(job['state'],job['state'])
        tone='ok' if job['state']=='indexed' else 'bad' if job['state'] in {'error','missing_link'} else 'off' if job['state'] in {'cancelled','missed','rejected'} else 'wait'
        message=e(event['url']) if event.get('url') else 'Ссылка DION не найдена в приглашении. Запись не запустится.'
        action=''
        if job['state'] in {'joining','recording'} or (job['state'] in {'scheduled','missing_link','rejected'} and (event.get('end') or 0)>now):
            choice='accepted' if job['decision']=='rejected' else 'rejected'
            label='Разрешить запись' if choice=='accepted' else 'Отклонить запись'
            action=f'''<form method="post" action="/mailboxes/{e(mailbox_id)}/meetings/{e(job['id'])}/decision">
              <input type="hidden" name="csrf" value="{e(session['csrf'])}"><input type="hidden" name="decision" value="{choice}">
              <button class="button secondary" type="submit">{label}</button></form>'''
        transcript=(f'<a class="text-link" href="/mailboxes/{e(mailbox_id)}/meetings/{e(job["id"])}/transcript">Открыть текст</a>'
                    if transcript_available(job) else '')
        rows.append(f'''<div class="meeting-row" id="meeting-{e(job['id'])}"><div class="meeting-main"><strong>{e(event.get('subject') or 'Встреча')}</strong>
          <small>{when(event.get('start'))} · {message}</small><span class="pill {tone}">{e(state)}</span></div>
          <div class="row-actions">{transcript}{action}</div></div>''')
    return ''.join(rows)


def archive_scopes(session):
    scopes = {f"mailbox:{m['id']}": m['email'] for m in accessible_mailboxes(session)}
    for archive in accessible_manual_archives(session):
        owner = UserStore().get(archive['owner_id'])
        scopes[f"personal:{owner['id']}"] = f"Личный архив · {owner['login']}"
    if session['role'] == 'admin':
        scopes['legacy'] = 'Исторический архив'
    return scopes


def fragment_time(hit):
    if hit['start'] is None:
        return ''
    start = int(hit['start'])
    return f'{start // 3600:02}:{start // 60 % 60:02}:{start % 60:02}'


async def search_page(request):
    session, redirect = require(request)
    if redirect:
        return redirect
    scopes = archive_scopes(session)
    query, scope, results = '', '', ''
    if request.method == 'POST':
        form = await form_with_csrf(request, session)
        if form is None:
            return Response(status_code=403)
        scope = str(form.get('scope', ''))
        if scope and scope not in scopes:
            return Response(status_code=404)
        query = str(form.get('q', '')).strip()[:500]
        if query:
            selected = (scope,) if scope else tuple(scopes)
            data = await asyncio.to_thread(lambda: LocalArchive().answer(query, selected))
            sources = []
            for hit in data['sources']:
                timestamp = fragment_time(hit)
                details = ' · '.join(part for part in (when(hit['started']), timestamp, hit['label']) if part)
                url = f"/meetings/{hit['job_id']}/transcript?fragment={hit['position']}#source-fragment"
                sources.append(f'''<li><a href="{e(url)}">{e(hit['title'])}</a>
                  <small class="muted">{e(details)}</small><blockquote>{e(hit['text'])}</blockquote></li>''')
            results = f'''<section class="surface search-results"><h2>Ответ по протоколам</h2>
              <p>{e(data['answer'])}</p>
              {'<h3>Источники</h3><ol>' + ''.join(sources) + '</ol>' if sources else ''}</section>'''
        else:
            results = problem('Введите вопрос или ключевые слова.')
    options = select_options([('', 'Все доступные архивы'), *scopes.items()], scope)
    body = f'''<header class="page-head"><div><h1>Поиск по протоколам</h1>
      <p class="muted">Задайте вопрос или введите ключевые слова. Ответ составляется из цитат.</p></div></header>
      <section class="surface search-results">
        <form method="post" action="/search" class="mail-form">
          <input type="hidden" name="csrf" value="{e(session['csrf'])}">
          <label class="full-width">Вопрос или ключевые слова
            <input name="q" value="{e(query)}" maxlength="500" required></label>
          <label>Область поиска<select name="scope">{options}</select></label>
          <div class="form-footer"><button class="button primary" type="submit">Найти</button></div>
        </form></section>{results}'''
    return shell('Поиск по протоколам', body, session)


async def old_search_page(request):
    _, redirect = require(request)
    return redirect or RedirectResponse('/search', status_code=303)


async def settings_page(request,error='',value=None):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    name=SettingsStore().bot_name() if value is None else value
    saved=request.query_params.get('saved')=='1'
    body=f'''<header class="page-head"><div><p class="context">Параметры сервиса</p><h1>Настройки</h1></div></header>
      <section class="surface form-surface"><div class="surface-head"><div><h2>Имя бота в DION</h2>
      <p class="muted">Так участники увидят бота при входе на следующие встречи.</p></div></div>
      <form method="post" action="/settings" class="mail-form"><input type="hidden" name="csrf" value="{e(session['csrf'])}">
      <label class="full-width">Отображаемое имя<input name="bot_name" value="{e(name)}" maxlength="60" required></label>
      <div class="form-footer"><span class="small muted">Имя применяется к новым подключениям.</span>
      <button class="button primary" type="submit">Сохранить</button></div></form></section>
      {problem(error) if error else '<div class="notice info" role="status">Имя сохранено.</div>' if saved else ''}'''
    return shell('Настройки',body,session)


async def save_settings(request):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    name=str(form.get('bot_name',''))
    try:SettingsStore().set_bot_name(name)
    except ValueError as exc:return await settings_page(request,error=str(exc),value=name)
    return RedirectResponse('/settings?saved=1',status_code=303)


async def mailbox_page(request,error='',values=None):
    session,redirect=require(request)
    if redirect:return redirect
    try:mailbox=accessible_mailbox(session,request.path_params['mailbox_id'])
    except KeyError:return Response(status_code=404)
    jobs=[j for j in JobStore().list() if j['event'].get('mailbox_id')==mailbox['id']]
    status='Приостановлен' if not mailbox['enabled'] else 'Ошибка подключения' if mailbox['last_error'] else 'Работает' if mailbox['last_sync'] else 'Ожидает проверки'
    tone='off' if not mailbox['enabled'] else 'bad' if mailbox['last_error'] else 'ok' if mailbox['last_sync'] else 'wait'
    csrf=e(session['csrf']);ident=e(mailbox['id']);email=e(mailbox['email'])
    body=f'''<a class="back" href="/mailboxes">← Все ящики</a><header class="page-head"><div>
      <p class="context">Почтовый ящик</p><h1>{email}</h1><p class="muted">Протоколы этого сотрудника сохраняются отдельно.</p></div>
      <span class="pill {tone}">{status}</span></header>
      {problem(error) if error else ''}<section class="detail-grid"><div class="surface stat"><span>Последняя проверка почты</span><strong>{when(mailbox['last_sync'])}</strong>
      <small>{'Код ошибки: '+e(mailbox['last_error']) if mailbox['last_error'] else 'Exchange EWS'}</small></div>
      <div class="surface stat"><span>Локальный архив</span><strong>Встречи · {email}</strong><small>Отдельная область поиска для этого ящика</small></div></section>
      <section class="surface"><div class="surface-head"><div><h2>Приглашения и встречи</h2><p class="muted">Запись разрешена по умолчанию. Отклонённая встреча не запускает бота.</p></div><span>{len(jobs)} всего</span></div>{meeting_rows(jobs,session,mailbox['id'])}</section>
      <section class="surface settings"><div><h2>Управление ящиком</h2><p class="muted">Приостановка отменяет новые подключения к встречам. Уже начатая запись завершается по обычным правилам.</p></div>
      <form method="post" action="/mailboxes/{ident}/toggle"><input type="hidden" name="csrf" value="{csrf}">
      <button class="button secondary" type="submit">{'Возобновить обработку' if not mailbox['enabled'] else 'Приостановить обработку'}</button></form></section>
      '''
    return shell(mailbox['email'],body,session)


async def add_manual_meeting(request):
    session,redirect=require(request)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    mailbox_id=request.path_params.get('mailbox_id') or str(form.get('mailbox_id',''))
    mailbox=None
    if mailbox_id:
        try:mailbox=accessible_mailbox(session,mailbox_id)
        except KeyError:return Response(status_code=404)
    values={key:str(form.get(key,'')) for key in ('subject','url','start','end')}
    meeting_password=str(form.get('meeting_password','')).strip()
    values['mailbox_id']=mailbox_id
    try:
        subject=values['subject'].strip();url=values['url'].strip()
        if not subject or len(subject)>120:raise ValueError('Укажите название до 120 символов')
        adapter=get_adapter(url)
        if meeting_password and not adapter.supports_manual_passcode:
            raise ValueError('Для этого сервиса отдельный код доступа не поддерживается')
        if len(meeting_password)>256 or any(char in meeting_password for char in '\r\n'):
            raise ValueError('Проверьте код доступа к встрече')
        start=datetime.fromisoformat(values['start']);end=datetime.fromisoformat(values['end'])
        if start.tzinfo or end.tzinfo:raise ValueError('Укажите местное время Москвы')
        start=start.replace(tzinfo=MOSCOW).timestamp();end=end.replace(tzinfo=MOSCOW).timestamp()
        if start<time.time()-60 or end<=start or end-start>4*3600:
            raise ValueError('Укажите будущее начало и окончание не позднее четырёх часов после него')
    except (ValueError,TypeError) as exc:
        return await dashboard(request,error=str(exc),values=values)
    if mailbox:
        create=lambda:JobStore().create_manual(mailbox,subject,url,start,end,meeting_password=meeting_password)
    else:
        def create():
            owner_id=session['user_id']
            try:archive=ManualArchiveStore().get(owner_id)
            except KeyError:
                project_id='local:personal:'+owner_id
                archive=ManualArchiveStore().ensure(owner_id,project_id)
            return JobStore().create_manual_for_user(archive,subject,url,start,end,meeting_password=meeting_password)
    try:key=await asyncio.to_thread(create)
    except ValueError as exc:return await dashboard(request,error=str(exc),values=values)
    except Exception:return await dashboard(request,error=('Не удалось создать встречу в выбранном ящике.' if mailbox else 'Не удалось создать личный архив. Повторите попытку.'),values=values)
    return RedirectResponse(f'/#meeting-{key}',status_code=303)


async def meeting_transcript_page(request):
    session, redirect = require(request)
    if redirect:
        return redirect
    job_id = request.path_params['job_id']
    if not JOB_ID.fullmatch(job_id):
        return Response(status_code=404)
    try:
        job = JobStore().get(job_id)
        mailbox_id = request.path_params.get('mailbox_id')
        if mailbox_id and job['event'].get('mailbox_id') != mailbox_id:
            return Response(status_code=404)
        scope, destination = accessible_job_destination(session, job)
    except KeyError:
        return Response(status_code=404)

    def load_protocol():
        archive = LocalArchive()
        content = archive.read(job_id, scope)
        if content is None:
            try:
                content = read_protocol(DATA / job_id / f'meeting-{job_id}.md')
            except FileNotFoundError:
                pass
        value = request.query_params.get('fragment', '')
        fragment = archive.fragment(job_id, scope, int(value)) if value.isascii() and value.isdigit() and len(value) <= 9 else None
        return content, fragment

    content, fragment = await asyncio.to_thread(load_protocol)
    if content is None:
        return Response(status_code=404)
    excerpt = ''
    if fragment:
        details = ' · '.join(part for part in (fragment_time(fragment), fragment['label']) if part)
        excerpt = f'''<section class="surface search-results" id="source-fragment"><h2>Найденный фрагмент</h2>
          <p class="muted">{e(details)}</p><blockquote>{e(fragment['text'])}</blockquote></section>'''
    body = f'''<a class="back" href="/">← К встречам</a>
      <header class="page-head"><div><p class="context">Протокол встречи</p><h1>{e(job['event'].get('subject') or 'Встреча')}</h1>
      <p class="muted">{when(job['event'].get('start'))} · {e(destination)}</p></div></header>{excerpt}
      <section class="surface transcript-surface"><pre>{e(content)}</pre></section>'''
    return shell('Текст встречи', body, session)


async def toggle_mailbox(request):
    session,redirect=require(request)
    if redirect:return redirect
    if await form_with_csrf(request,session) is None:return Response(status_code=403)
    mailbox_id=request.path_params['mailbox_id']
    try:
        mailbox=accessible_mailbox(session,mailbox_id)
        MailboxStore().set_enabled(mailbox_id,not mailbox['enabled'])
    except KeyError:return Response(status_code=404)
    return RedirectResponse('/mailboxes/'+mailbox_id,status_code=303)


async def update_credentials(request):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    mailbox_id=request.path_params['mailbox_id']
    try:mailbox=MailboxStore().get(mailbox_id)
    except KeyError:return Response(status_code=404)
    values={'email':mailbox['email'],'username':str(form.get('username','')).strip(),
            'password':str(form.get('password','')),'ews_url':str(form.get('ews_url','')).strip()}
    try:
        if profile() == 'production':
            values['ews_url'] = ews_endpoint()
        await asyncio.to_thread(validate_connection,values)
        MailboxStore().update_credentials(mailbox_id,values['username'],values['password'],values['ews_url'])
    except Exception:
        return await user_page(request,error='Не удалось проверить новые данные Exchange. Прежний доступ сохранён.',owner_id=mailbox['owner_id'])
    return RedirectResponse('/users/'+mailbox['owner_id'],status_code=303)


async def assign_mailbox(request):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    mailbox_id=request.path_params['mailbox_id']
    try:
        UserStore().get(str(form.get('owner_id','')))
        MailboxStore().assign(mailbox_id,str(form['owner_id']))
    except KeyError:return Response(status_code=404)
    return RedirectResponse('/users/'+str(form['owner_id']),status_code=303)


async def decide_meeting(request):
    session,redirect=require(request)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    mailbox_id=request.path_params.get('mailbox_id');job_id=request.path_params['job_id']
    try:
        job=JobStore().get(job_id)
        if mailbox_id and job['event'].get('mailbox_id')!=mailbox_id:return Response(status_code=404)
        accessible_job_destination(session,job)
        mailbox_id=job['event'].get('mailbox_id')
        JobStore().set_decision(job_id,str(form.get('decision','')))
    except KeyError:return Response(status_code=404)
    except ValueError:return Response('Решение для этой встречи уже нельзя изменить.',status_code=409)
    if request.url.path.startswith('/meetings/'):
        query=meeting_filter_query(request.query_params)
        return RedirectResponse('/'+('?'+query if query else ''),status_code=303)
    return RedirectResponse('/mailboxes/'+mailbox_id,status_code=303)


async def users_page(request,error='',values=None):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    values=values or {}
    rows=''.join(f'''<a class="user-row" href="/users/{e(u['id'])}"><div><strong>{e(u['display_name'])}</strong>
       <small>{e(u['login'])} · {'Администратор' if u['role']=='admin' else 'Пользователь'}</small></div><span>Настроить почту →</span></a>'''
       for u in UserStore().list())
    body=f'''<header class="page-head"><div><p class="context">Доступ</p><h1>Пользователи</h1>
       <p class="muted">Администратор создаёт пользователей и назначает им ящики.</p></div>
       <button class="button primary" type="button" data-modal-open="create-user-dialog">Создать пользователя</button></header>
       <section class="surface"><div class="surface-head"><h2>Учётные записи</h2></div>{rows}</section>
       <dialog id="create-user-dialog" class="form-dialog" aria-labelledby="create-user-title" {'data-auto-open' if error else ''}>
       <div class="dialog-head"><h2 id="create-user-title">Создать пользователя</h2>
       <form method="dialog"><button class="dialog-close" aria-label="Закрыть окно">×</button></form></div>
       {problem(error) if error else ''}<form method="post" action="/users" class="mail-form"><input type="hidden" name="csrf" value="{e(session['csrf'])}">
       <label>Имя<input name="display_name" autocomplete="name" value="{e(values.get('display_name',''))}" required></label>
       <label>Логин<input name="login" autocomplete="username" value="{e(values.get('login',''))}" required></label>
       <label>Пароль<input type="password" name="password" autocomplete="new-password" minlength="12" required></label>
       <label>Роль<select name="role">{select_options([('user','Пользователь'),('admin','Администратор')],values.get('role','user'))}</select></label>
       <div class="form-footer"><p class="small muted">Пароль показывается только при вводе. Передайте его пользователю самостоятельно.</p>
       <button class="button primary" type="submit">Создать</button></div></form></dialog>'''
    return shell('Пользователи',body,session)


async def user_page(request,error='',values=None,owner_id=None):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    owner_id=owner_id or request.path_params.get('user_id') or BUILTIN_ADMIN
    try:user=UserStore().get(owner_id)
    except KeyError:return Response(status_code=404)
    values=values or {}
    boxes=[box for box in MailboxStore().list() if box['owner_id']==owner_id]
    all_users=UserStore().list()
    fixed_ews = 'readonly' if profile() == 'production' else ''
    cards=[]
    for box in boxes:
        ident=e(box['id'])
        options=select_options([(person['id'],f"{person['display_name']} ({person['login']})") for person in all_users],owner_id)
        cards.append(f'''<div class="connection-card"><div class="surface-head"><div><h2>{e(box['email'])}</h2>
          <p class="muted">{'Обработка включена' if box['enabled'] else 'Обработка приостановлена'} · {e(box['last_error'] or 'Exchange EWS')}</p></div>
          <a href="/mailboxes/{ident}">Открыть встречи</a></div>
          <div class="connection-actions"><details><summary>Обновить подключение</summary>
          <form method="post" action="/mailboxes/{ident}/credentials" class="mail-form">
          <input type="hidden" name="csrf" value="{e(session['csrf'])}">
          <label>Доменный логин<input name="username" value="{e(box['username'])}" required></label>
          <label>Новый пароль<input name="password" type="password" autocomplete="new-password" required></label>
          <label>Адрес Exchange EWS<input name="ews_url" type="url" value="{e(box['ews_url'])}" {fixed_ews} required></label>
          <div class="form-footer"><span></span><button class="button secondary">Проверить и сохранить</button></div></form></details>
          <details><summary>Передать другому пользователю</summary><form method="post" action="/mailboxes/{ident}/assign" class="mail-form">
          <input type="hidden" name="csrf" value="{e(session['csrf'])}">
          <label>Пользователь<select name="owner_id" required>{options}</select></label>
          <div class="form-footer"><span></span><button class="button secondary">Сохранить назначение</button></div></form></details></div></div>''')
    body=f'''<a class="back" href="/users">← Пользователи</a><header class="page-head"><div>
      <p class="context">Подключения пользователя</p><h1>{e(user['display_name'])}</h1><p class="muted">{e(user['login'])} · {'Администратор' if user['role']=='admin' else 'Пользователь'}</p></div></header>
      {problem(error) if error else ''}<section class="surface"><div class="surface-head"><h2>Подключённые ящики</h2><span>{len(boxes)} всего</span></div>
      {''.join(cards) if cards else '<div class="empty"><h3>Ящиков пока нет</h3><p>Подключите корпоративную почту этого пользователя ниже.</p></div>'}</section>
      <section class="surface form-surface"><div class="surface-head"><div><h2>Подключить почту</h2>
      <p class="muted">Проверим Exchange и подготовим отдельную область архива для ящика.</p></div></div>
      <form method="post" action="/users/{e(owner_id)}/mailboxes" class="mail-form">
      <input type="hidden" name="csrf" value="{e(session['csrf'])}"><input type="hidden" name="owner_id" value="{e(owner_id)}">
      <label>Адрес почты<input name="email" type="email" value="{e(values.get('email',''))}" required></label>
      <label>Доменный логин<input name="username" value="{e(values.get('username',''))}" required></label>
      <label>Пароль почты<input name="password" type="password" autocomplete="new-password" required></label>
      <label>Адрес Exchange EWS<input name="ews_url" type="url" value="{e(values.get('ews_url') or os.getenv('EXCHANGE_URL','https://mail.example.com/EWS/Exchange.asmx'))}" {fixed_ews} required></label>
      <div class="form-footer"><p class="small muted">Пароль сохраняется в зашифрованном виде и не отображается повторно.</p>
      <button class="button primary">Проверить и подключить</button></div></form></section>'''
    return shell(user['display_name'],body,session)


async def add_user(request):
    session,redirect=require(request,admin=True)
    if redirect:return redirect
    form=await form_with_csrf(request,session)
    if form is None:return Response(status_code=403)
    try:
        UserStore().create(*(str(form.get(k,'')) for k in ('login','display_name','password','role')))
    except ValueError as exc:
        return await users_page(request,error=str(exc),values=form)
    except sqlite3.IntegrityError:
        return await users_page(request,error='Такой логин уже занят.',values=form)
    return RedirectResponse('/users',status_code=303)


async def guide(request):
    session,redirect=require(request)
    if redirect:return redirect
    return RedirectResponse('/',status_code=303)


class CommissionGate:
    """The demo cannot change meeting data or touch Exchange."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and commission():
            path, method = scope['path'], scope['method']
            allowed_post = path in ('/login', '/logout', '/search')
            hidden = path.startswith(('/mailboxes', '/users', '/settings'))
            if hidden or (method not in ('GET', 'HEAD') and not (method == 'POST' and allowed_post)):
                response = Response(status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app=Starlette(middleware=[Middleware(CommissionGate)], routes=[Route('/health',health),Route('/admin.css',stylesheet),Route('/admin.js',script),Route('/favicon.ico',favicon),
    Route('/login',login_page),Route('/login',login,methods=['POST']),Route('/logout',logout,methods=['POST']),
    Route('/',dashboard),Route('/guide',guide),Route('/chatgpt',old_search_page),
    Route('/search',search_page,methods=['GET','POST']),
    Route('/settings',settings_page),Route('/settings',save_settings,methods=['POST']),
    Route('/users',users_page),Route('/users',add_user,methods=['POST']),
    Route('/users/{user_id}',user_page),Route('/users/{user_id}/mailboxes',add_mailbox,methods=['POST']),
    Route('/mailboxes',mailboxes_page),Route('/mailboxes',add_mailbox,methods=['POST']),
    Route('/meetings/manual',add_manual_meeting,methods=['POST']),
    Route('/meetings/{job_id}/decision',decide_meeting,methods=['POST']),
    Route('/meetings/{job_id}/transcript',meeting_transcript_page),
    Route('/mailboxes/{mailbox_id}',mailbox_page),Route('/mailboxes/{mailbox_id}/toggle',toggle_mailbox,methods=['POST']),
    Route('/mailboxes/{mailbox_id}/credentials',update_credentials,methods=['POST']),
    Route('/mailboxes/{mailbox_id}/assign',assign_mailbox,methods=['POST']),
    Route('/mailboxes/{mailbox_id}/meetings',add_manual_meeting,methods=['POST']),
    Route('/mailboxes/{mailbox_id}/meetings/{job_id}/transcript',meeting_transcript_page),
    Route('/mailboxes/{mailbox_id}/meetings/{job_id}/decision',decide_meeting,methods=['POST'])])

if __name__=='__main__':
    uvicorn.run(app, host=os.getenv('ADMIN_BIND', '127.0.0.1'),
                port=int(os.getenv('ADMIN_PORT', '8784')), access_log=False)
