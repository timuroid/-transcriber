"""Cisco Webex browser meeting links and guest entry."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page

from .base import MeetingAdapter


class WebexAdapter(MeetingAdapter):
    id = "webex"
    name = "Webex"
    url_hint = "https://<сайт>.webex.com/meet/<комната> или .../j.php?MTID=..."
    supports_manual_passcode = True

    def supports_url(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not host.endswith(".webex.com"):
            return False
        if re.fullmatch(r"/meet/[A-Za-z0-9._-]+/?", parsed.path):
            return True
        if re.fullmatch(r"/(?:[A-Za-z0-9._-]+/)?j\.php", parsed.path):
            return bool(parse_qs(parsed.query).get("MTID"))
        return False

    def media_target(self, page: Page):
        for frame in page.frames:
            if frame != page.main_frame and urlparse(frame.url).hostname == "web.webex.com" and urlparse(frame.url).path.startswith("/meeting"):
                return frame
        raise RuntimeError("Webex: окно совещания не открылось")

    def join_guest(self, page: Page, url: str, name: str, *, before_enter=None, password=None,
                   lobby_timeout_ms=90_000) -> None:
        page.goto(url, wait_until="commit")
        browser_label = re.compile(
            r"Присоединиться из этого браузера|Join from this browser|Join from your browser", re.I
        )
        browser_button = page.get_by_role("button", name=browser_label).or_(
            page.get_by_role("link", name=browser_label)
        ).first
        browser_button.wait_for(timeout=45000)
        reject = page.get_by_role("button", name=re.compile(r"^Отклонить$|^Reject$", re.I))
        if reject.count():
            reject.first.click(timeout=10000)
        browser_button.click(timeout=30000)
        meeting_frame = 'iframe[src^="https://web.webex.com/meeting"]'
        page.locator(meeting_frame).wait_for(timeout=45000)
        frame = page.frame_locator(meeting_frame)
        for _ in range(2):
            skip = frame.get_by_role("button", name=re.compile(r"Продолжить без использования микрофона(?: и камеры)?|Continue without (?:microphone|audio)(?: and camera)?", re.I))
            if skip.count():
                skip.first.click()
        field = frame.get_by_role("textbox", name=re.compile(r"^Имя$|^Name$", re.I))
        field.wait_for(timeout=45000)
        field.fill(name)
        passcode = frame.get_by_role("textbox", name=re.compile(r"пароль|код доступа|meeting password|passcode", re.I))
        if passcode.count():
            if not password:
                raise ValueError("Webex запросил пароль совещания; укажите его в приглашении")
            passcode.first.fill(password)
        if before_enter:
            before_enter(page)
        frame.get_by_role("button", name=re.compile(r"Присоединиться к совещанию|Join meeting", re.I)).first.click(timeout=30000)
        participants = frame.get_by_role("button", name=re.compile(r"участник|participant", re.I))
        participants.first.wait_for(timeout=lobby_timeout_ms)
        participants.first.click()
        frame.get_by_role("heading", name=re.compile(r"Участники\s*\(\d+\)|Participants\s*\(\d+\)", re.I)).first.wait_for(timeout=10000)

    def set_microphone(self, page: Page, enabled: bool) -> None:
        frame = page.frame_locator('iframe[src^="https://web.webex.com/meeting"]')
        name = r"Микрофон сейчас отключен|Включить микрофон|Unmute" if enabled else r"Микрофон сейчас включен|Выключить микрофон|Mute"
        button = frame.get_by_role("button", name=re.compile(name, re.I))
        if button.count():
            button.first.click(timeout=10000)

    def wait_for_participant(self, page: Page, name: str) -> None:
        frame = page.frame_locator('iframe[src^="https://web.webex.com/meeting"]')
        frame.get_by_text(name, exact=True).first.wait_for(timeout=30000)

    def meeting_state(self, page: Page) -> dict:
        if page.is_closed():
            return {"ended": True, "others": 0}
        frame = page.frame_locator('iframe[src^="https://web.webex.com/meeting"]')
        heading = frame.get_by_role("heading", name=re.compile(r"Участники\s*\(\d+\)|Participants\s*\(\d+\)", re.I))
        if not heading.count():
            opener = frame.get_by_role("button", name=re.compile(r"участник|participant", re.I))
            if opener.count():
                opener.first.click()
        if not heading.count():
            return {"ended": True, "others": 0}
        match = re.search(r"\d+", heading.first.inner_text())
        if not match:
            raise RuntimeError("Webex: число участников недоступно")
        return {"ended": False, "others": max(0, int(match.group()) - 1)}
