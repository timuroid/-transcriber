"""Yandex Telemost browser meeting links and guest entry."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from playwright.sync_api import Page

from .base import MeetingAdapter


class TelemostAdapter(MeetingAdapter):
    id = "telemost"
    name = "Яндекс Телемост"
    url_hint = "https://telemost.yandex.ru/j/<номер>"

    def supports_url(self, url: str) -> bool:
        parsed = urlparse(url)
        return (parsed.scheme == "https"
                and parsed.hostname in {"telemost.yandex.ru", "telemost.360.yandex.ru"}
                and bool(re.fullmatch(r"/j/\d{6,15}/?", parsed.path)))

    def grant_media_permissions(self, context, url: str) -> None:
        super().grant_media_permissions(context, url)
        other = "telemost.360.yandex.ru" if urlparse(url).hostname == "telemost.yandex.ru" else "telemost.yandex.ru"
        context.grant_permissions(["microphone", "camera"], origin=f"https://{other}")

    def media_target(self, page: Page):
        for frame in page.frames:
            if frame != page.main_frame and (urlparse(frame.url).hostname or "").endswith("yandex.ru"):
                return frame
        raise RuntimeError("Телемост: окно звонка не открылось")

    def join_guest(self, page: Page, url: str, name: str, *, before_enter=None, password=None) -> None:
        page.goto(url, wait_until="domcontentloaded")
        browser_button = page.get_by_role("button", name=re.compile(r"Продолжить в браузере|Continue in browser", re.I))
        browser_button.wait_for(timeout=45000)
        browser_button.first.click(timeout=30000)
        page.locator("#app iframe").wait_for(timeout=45000)
        frame = page.frame_locator("#app iframe")
        field = frame.get_by_role("textbox")
        field.wait_for(timeout=45000)
        field.fill(name)
        if before_enter:
            before_enter(page)
        frame.get_by_role("button", name=re.compile(r"^Подключиться$|Join call", re.I)).first.click(timeout=30000)
        frame.get_by_role("button", name=re.compile(r"^Участники$|Participants", re.I)).first.wait_for(timeout=60000)

    def set_microphone(self, page: Page, enabled: bool) -> None:
        frame = page.frame_locator("#app iframe")
        name = r"Включить микрофон|Unmute" if enabled else r"Выключить микрофон|Mute"
        button = frame.get_by_role("button", name=re.compile(name, re.I))
        if button.count():
            button.last.click(timeout=10000)

    def wait_for_participant(self, page: Page, name: str) -> None:
        frame = page.frame_locator("#app iframe")
        frame.get_by_role("button", name=re.compile(r"^Участники$|Participants", re.I)).click()
        frame.get_by_text(name, exact=True).first.wait_for(timeout=30000)

    def meeting_state(self, page: Page) -> dict:
        if page.is_closed():
            return {"ended": True, "others": 0}
        button = page.frame_locator("#app iframe").get_by_role("button", name=re.compile(r"^Участники$|Participants", re.I))
        if not button.count():
            return {"ended": True, "others": 0}
        match = re.search(r"\d+", button.first.inner_text())
        if not match:
            raise RuntimeError("Телемост: число участников недоступно")
        return {"ended": False, "others": max(0, int(match.group()) - 1)}
