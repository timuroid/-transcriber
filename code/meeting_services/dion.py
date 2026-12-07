"""DION guest-entry steps and in-meeting microphone controls."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from playwright.sync_api import Page

from .base import MeetingAdapter


PARTICIPANT_COUNT = re.compile(
    r"^\s*(?:(?:Участники|Participants)\s*[:(]?\s*\d+\s*\)?|"
    r"\d+\s+(?:участник(?:а|ов)?|participants?))\s*$",
    re.IGNORECASE,
)


class DionAdapter(MeetingAdapter):
    id = "dion"
    name = "DION"
    url_hint = "https://dion.vc/event/…"

    def supports_url(self, url: str) -> bool:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "dion.vc"
            and parsed.username is None
            and parsed.password is None
            and parsed.path.startswith("/event/")
            and bool(parsed.path.removeprefix("/event/").strip("/"))
        )

    def join_guest(self, page: Page, url: str, name: str, *, before_enter=None, password=None) -> None:
        page.goto(url, wait_until="domcontentloaded")
        page.get_by_role("textbox", name="Имя").fill(name, timeout=30000)
        page.get_by_role("button", name="Войти как гость").click()
        if before_enter:before_enter(page)
        page.get_by_role("button", name=re.compile(r"^Войти(?: в конференцию)?$")).click(timeout=45000)
        page.locator("#open-speakers-list-button").wait_for(timeout=45000)

    def set_microphone(self, page: Page, enabled: bool) -> None:
        before, after = ("off", "on") if enabled else ("on", "off")
        toggle = self._microphone_button(page, before)
        if toggle.count():
            toggle.click(timeout=10000)
            page.locator(f"#btn-microphone-{after}:visible").first.wait_for(timeout=10000)
        elif not self._microphone_button(page, after).count():
            raise RuntimeError("DION: состояние микрофона недоступно")

    @staticmethod
    def _microphone_button(page: Page, state: str):
        selector = f"#btn-microphone-{state}:visible"
        toolbar_button = page.locator(f"footer {selector}").first
        return toolbar_button if toolbar_button.count() else page.locator(selector).first

    def meeting_state(self, page: Page) -> dict:
        if page.is_closed():return {'ended':True,'others':0}
        button=page.locator('#open-speakers-list-button')
        if not button.count():return {'ended':True,'others':0}
        counter = page.get_by_test_id('speakers-list_speakers-count').or_(
            page.get_by_text(PARTICIPANT_COUNT)
        ).first
        if not counter.is_visible():
            button.click()
        counter.wait_for(state='visible', timeout=5000)
        count = re.search(r'\d+', counter.inner_text())
        if not count:raise RuntimeError('DION participant count is unavailable')
        return {'ended':False,'others':max(0,int(count.group())-1)}
