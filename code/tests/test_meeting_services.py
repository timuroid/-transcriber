"""Verify routing remains safe when additional meeting adapters are registered."""

from __future__ import annotations

import sys
import unittest
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_services import DionAdapter, MeetingAdapter, get_adapter  # noqa: E402
from meeting_services.registry import AdapterRegistry, UnsupportedMeetingUrl  # noqa: E402
from job_store import JobStore  # noqa: E402


class ExampleAdapter(MeetingAdapter):
    id = "example"
    name = "Example"
    url_hint = "https://meet.example.test/room/…"

    def supports_url(self, url: str) -> bool:
        parsed = urlparse(url)
        return parsed.hostname == "meet.example.test" and parsed.path.startswith("/room/")

    def join_guest(self, page, url: str, name: str, *, before_enter=None, password=None) -> None:
        raise NotImplementedError

    def set_microphone(self, page, enabled: bool) -> None:
        raise NotImplementedError


class RegistryTests(unittest.TestCase):
    def test_dion_exact_host_and_room_are_required(self) -> None:
        registry = AdapterRegistry((DionAdapter(),))
        self.assertEqual(registry.resolve("https://dion.vc/event/synthetic-test-room").id, "dion")
        for url in (
            "http://dion.vc/event/test",
            "https://dion.vc.evil.example/event/test",
            "https://dion.vc/event/",
            "https://user:password@dion.vc/event/test",
            "https://other.example/room/test",
            "https://[broken/event/test",
        ):
            with self.subTest(url=url), self.assertRaises(UnsupportedMeetingUrl):
                registry.resolve(url)

    def test_new_adapter_is_selected_without_changing_the_runner(self) -> None:
        registry = AdapterRegistry((DionAdapter(), ExampleAdapter()))
        self.assertEqual(registry.resolve("https://meet.example.test/room/42").id, "example")
        self.assertEqual(registry.resolve("https://dion.vc/event/42").id, "dion")

    def test_dion_reads_current_participant_count_after_opening_the_panel(self) -> None:
        page = MagicMock()
        page.is_closed.return_value = False
        page.locator.return_value.count.return_value = 1
        counter = page.get_by_test_id.return_value.or_.return_value.first
        counter.is_visible.return_value = False
        counter.inner_text.return_value = "2 участника"
        self.assertEqual(DionAdapter().meeting_state(page), {"ended": False, "others": 1})
        page.locator.return_value.click.assert_called_once()
        counter.wait_for.assert_called_once_with(state="visible", timeout=5000)

    def test_dion_prefers_the_toolbar_when_the_microphone_control_is_duplicated(self) -> None:
        page = MagicMock()
        toolbar = MagicMock()
        muted = MagicMock()
        toolbar.first.count.return_value = 1
        page.locator.side_effect = {
            "footer #btn-microphone-on:visible": toolbar,
            "#btn-microphone-off:visible": muted,
        }.__getitem__
        DionAdapter().set_microphone(page, False)
        toolbar.first.click.assert_called_once_with(timeout=10000)
        muted.first.wait_for.assert_called_once_with(timeout=10000)

    def test_webex_zoom_and_telemost_invitation_links(self) -> None:
        expected = {
            'https://example.webex.com/meet/synthetic-host': 'webex',
            'https://company.webex.com/company/j.php?MTID=m123abc': 'webex',
            'https://zoom.us/j/93337396168?pwd=encoded': 'zoom',
            'https://us02web.zoom.us/j/123456789?pwd=encoded': 'zoom',
            'https://app.zoom.us/wc/93337396168/join?pwd=encoded': 'zoom',
            'https://telemost.yandex.ru/j/1234567890': 'telemost',
            'https://telemost.360.yandex.ru/j/1234567890': 'telemost',
        }
        for url, service in expected.items():
            with self.subTest(url=url):
                self.assertEqual(get_adapter(url).id, service)

    def test_similar_domains_and_unrelated_pages_are_rejected(self) -> None:
        for url in (
            'https://webex.com.evil.example/meet/user',
            'https://web.webex.com/meetings',
            'https://company.webex.com/company/j.php',
            'https://zoom.us.evil.example/j/123456789',
            'https://zoom.us/j/not-a-number',
            'https://zoom.us:8443/j/123456789',
            'https://telemost.yandex.ru.evil.example/j/1234567890',
            'https://telemost.yandex.ru/@/',
        ):
            with self.subTest(url=url), self.assertRaises(UnsupportedMeetingUrl):
                get_adapter(url)

    def test_manual_passcode_is_encrypted_and_hidden_from_lists(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'jobs.sqlite3'
            store = JobStore(path)
            key = store.create_manual_for_user(
                {'owner_id': 'tester', 'project_id': 'archive'}, 'Test',
                'https://zoom.us/j/123456789?pwd=token', 2000000000, 2000003600,
                meeting_password='separate-code',
            )
            raw = sqlite3.connect(path).execute(
                'SELECT meeting_password,event FROM jobs WHERE id=?', (key,)
            ).fetchone()
            self.assertNotIn(b'separate-code', raw[0])
            self.assertNotIn('separate-code', raw[1])
            self.assertNotIn('meeting_password', store.get(key))
            self.assertNotIn('meeting_password', store.list()[0])
            self.assertEqual(store.get(key, include_password=True)['meeting_password'], 'separate-code')
            self.assertEqual((Path(folder) / 'jobs.key').stat().st_mode & 0o777, 0o600)

    def test_adapter_prepares_media_capture_for_its_origin(self) -> None:
        context = MagicMock()
        adapter = ExampleAdapter()
        adapter.grant_media_permissions(context, "https://meet.example.test/room/42")
        adapter.configure_recorder(context, "https://meet.example.test/room/42")
        context.grant_permissions.assert_called_once_with(["microphone", "camera"], origin="https://meet.example.test")
        self.assertIn("__meetingRecorder", context.add_init_script.call_args.kwargs["script"])

    def test_duplicate_service_ids_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            AdapterRegistry((DionAdapter(), DionAdapter()))

    def test_ambiguous_url_is_rejected(self) -> None:
        class OverlappingAdapter(ExampleAdapter):
            def supports_url(self, url: str) -> bool:
                return DionAdapter().supports_url(url)

        registry = AdapterRegistry((DionAdapter(), OverlappingAdapter()))
        with self.assertRaises(UnsupportedMeetingUrl):
            registry.resolve("https://dion.vc/event/test")


if __name__ == "__main__":
    unittest.main()
