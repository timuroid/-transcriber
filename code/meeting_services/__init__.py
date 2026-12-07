"""Browser meeting adapters available to the shared recorder workflow."""

from .base import MeetingAdapter
from .dion import DionAdapter
from .webex import WebexAdapter
from .zoom import ZoomAdapter
from .telemost import TelemostAdapter
from .registry import AdapterRegistry, UnsupportedMeetingUrl


# Add a new adapter here; the recording, transcription and UI code stay unchanged.
REGISTRY = AdapterRegistry((DionAdapter(), WebexAdapter(), ZoomAdapter(), TelemostAdapter()))


def get_adapter(url: str) -> MeetingAdapter:
    return REGISTRY.resolve(url)
