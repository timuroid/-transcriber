"""Select exactly one meeting adapter for a safe HTTPS URL."""

from __future__ import annotations

from urllib.parse import urlparse

from .base import MeetingAdapter


class UnsupportedMeetingUrl(ValueError):
    pass


class AdapterRegistry:
    def __init__(self, adapters: tuple[MeetingAdapter, ...]) -> None:
        ids = [adapter.id for adapter in adapters]
        if len(ids) != len(set(ids)):
            raise ValueError("Идентификаторы адаптеров должны быть уникальными")
        self.adapters = adapters

    def resolve(self, url: str) -> MeetingAdapter:
        try:
            parsed = urlparse(url)
            valid = (parsed.scheme == "https" and bool(parsed.hostname)
                     and parsed.port in (None, 443) and not parsed.username and not parsed.password)
        except ValueError as exc:
            raise UnsupportedMeetingUrl("Некорректная ссылка на встречу") from exc
        if not valid:
            raise UnsupportedMeetingUrl("Нужна HTTPS-ссылка на встречу без логина и пароля в адресе")
        matches = [adapter for adapter in self.adapters if adapter.supports_url(url)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise UnsupportedMeetingUrl("Ссылка одновременно подходит нескольким адаптерам")
        supported = ", ".join(adapter.url_hint for adapter in self.adapters)
        raise UnsupportedMeetingUrl(f"Для этой ссылки пока нет сценария входа. Поддерживается: {supported}")
