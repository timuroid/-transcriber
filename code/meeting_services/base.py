"""Contract for service-specific browser joining and media controls."""

from __future__ import annotations

from abc import ABC, abstractmethod
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Page

from .media import WEBRTC_RECORDER


class MeetingAdapter(ABC):
    id: str
    name: str
    url_hint: str
    recorder_script: str = WEBRTC_RECORDER
    supports_manual_passcode: bool = False

    @abstractmethod
    def supports_url(self, url: str) -> bool:
        """Return true only for meeting URLs understood by this adapter."""

    @abstractmethod
    def join_guest(self, page: Page, url: str, name: str, *, before_enter=None, password=None) -> None:
        """Join a room and return only when its in-meeting UI is ready."""

    @abstractmethod
    def set_microphone(self, page: Page, enabled: bool) -> None:
        """Switch the guest microphone to the requested state."""

    def configure_recorder(self, context: BrowserContext, url: str) -> None:
        """Prepare capture before navigation; override for non-WebRTC clients."""
        context.add_init_script(script=self.recorder_script)

    def media_target(self, page: Page):
        """Return the page or meeting iframe that owns the WebRTC tracks."""
        return page

    def grant_media_permissions(self, context: BrowserContext, url: str) -> None:
        parsed = urlparse(url)
        context.grant_permissions(["microphone", "camera"], origin=f"{parsed.scheme}://{parsed.netloc}")

    def wait_for_participant(self, page: Page, name: str) -> None:
        page.get_by_text(name, exact=True).first.wait_for(timeout=20000)

    def start_recording(self, page: Page) -> int:
        target = self.media_target(page)
        target.wait_for_function("window.__meetingAudioTracks?.some(track => track.readyState === 'live')", timeout=20000)
        return target.evaluate("window.__meetingRecorder.start()")

    def stop_recording(self, page: Page) -> str:
        """Return base64-encoded audio; the runner writes it to disk."""
        return self.media_target(page).evaluate("window.__meetingRecorder.stop()")

    def meeting_state(self, page: Page) -> dict:
        """Implement for each calendar-enabled provider; fail explicitly otherwise."""
        raise NotImplementedError(f'{self.name}: automatic end detection is not implemented')
