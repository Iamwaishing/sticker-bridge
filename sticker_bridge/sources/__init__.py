"""Source adapter registry."""

from sticker_bridge.sources.base import BaseSource
from sticker_bridge.sources.kakao import KakaoSource
from sticker_bridge.sources.local import LocalSource

__all__ = ["BaseSource", "KakaoSource", "LocalSource"]
