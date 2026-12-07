"""Zoom browser meeting links and guest entry."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from playwright.sync_api import Page

from .base import MeetingAdapter


class ZoomAdapter(MeetingAdapter):
    id = "zoom"
    name = "Zoom"
    url_hint = "https://zoom.us/j/<номер> или https://app.zoom.us/wc/<номер>/join"
    supports_manual_passcode = True

    def supports_url(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not (host == "zoom.us" or host.endswith(".zoom.us")):
            return False
        return bool(re.fullmatch(r"/j/\d{9,11}/?", parsed.path)
                    or re.fullmatch(r"/wc/\d{9,11}/join/?", parsed.path))

    def grant_media_permissions(self, context, url: str) -> None:
        super().grant_media_permissions(context, url)
        if urlparse(url).hostname != "app.zoom.us":
            context.grant_permissions(["microphone", "camera"], origin="https://app.zoom.us")

    def media_target(self, page: Page):
        for frame in page.frames:
            if frame != page.main_frame and urlparse(frame.url).hostname == "app.zoom.us":
                return frame
        raise RuntimeError("Zoom: браузерный клиент не открылся")

    def join_guest(self, page: Page, url: str, name: str, *, before_enter=None, password=None) -> None:
        page.goto(url, wait_until="domcontentloaded")
        reject = page.get_by_role("button", name=re.compile(r"Отклонить файлы cookie|Reject (?:all )?cookies", re.I))
        if reject.count():
            reject.first.click(timeout=10000)
        browser_button = page.get_by_role("button", name=re.compile(r"Присоединиться в браузере|Join from (?:your |this )?browser", re.I))
        browser_button.wait_for(timeout=45000)
        if reject.count():
            reject.first.click(timeout=10000)
        browser_button.first.click(timeout=30000)
        page.locator("iframe#webclient").wait_for(timeout=45000)
        frame = page.frame_locator("iframe#webclient")
        for _ in range(2):
            skip = frame.get_by_role("button", name=re.compile(r"Продолжить без микрофона и камеры|Continue without microphone and camera", re.I))
            if skip.count():
                skip.click()
        field = frame.get_by_role("textbox", name=re.compile(r"Ваше имя|Your Name|Your name", re.I))
        field.wait_for(timeout=45000)
        field.fill(name)
        passcode = frame.get_by_role("textbox", name=re.compile(r"пароль|код доступа|passcode|password", re.I))
        if passcode.count():
            if not password:
                raise ValueError("Zoom запросил код доступа; укажите его в приглашении")
            passcode.first.fill(password)
        if before_enter:
            before_enter(page)
        frame.get_by_role("button", name=re.compile(r"^(Войти|Присоединиться|Join)$", re.I)).click(timeout=30000)
        frame.get_by_role("button", name=re.compile(r"open the participants list pane|Участники|Participants", re.I)).first.wait_for(timeout=60000)

    def set_microphone(self, page: Page, enabled: bool) -> None:
        frame = page.frame_locator("iframe#webclient")
        muted = frame.get_by_role("button", name=re.compile(r"^(unmute|включить звук|включить микрофон)$", re.I))
        live = frame.get_by_role("button", name=re.compile(r"^(mute|выключить звук|выключить микрофон)$", re.I))
        if enabled and muted.count():
            muted.first.click(timeout=10000)
        elif not enabled and live.count():
            live.first.click(timeout=10000)
        elif enabled and not live.count():
            raise RuntimeError("Zoom: микрофон не подключён к звонку")

    def wait_for_participant(self, page: Page, name: str) -> None:
        frame = page.frame_locator("iframe#webclient")
        frame.get_by_role("button", name=re.compile(r"open the participants list pane|Участники|Participants", re.I)).first.click()
        frame.get_by_text(name, exact=True).first.wait_for(timeout=30000)

    def meeting_state(self, page: Page) -> dict:
        if page.is_closed():
            return {"ended": True, "others": 0}
        frame = page.frame_locator("iframe#webclient")
        button = frame.get_by_role("button", name=re.compile(r"open the participants list pane|Участники|Participants", re.I))
        if not button.count():
            return {"ended": True, "others": 0}
        text = button.first.inner_text()
        count = re.search(r"\d+", text)
        if not count:
            raise RuntimeError("Zoom: число участников недоступно")
        return {"ended": False, "others": max(0, int(count.group()) - 1)}
