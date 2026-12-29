"""Abstract base class and shared options for target platform exporters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from sticker_bridge.models import StickerItem, StickerPack, TargetExportResult

ProgressCallback = Callable[[str, int, int, str], None]


@dataclass
class TargetOptions:
    """User-configurable options passed to target exporters."""

    title: str | None = None
    author: str | None = None
    force_static: bool = False
    default_emoji: str = "😊"

    # Telegram Bot API auto-publish options
    telegram_upload: bool = False
    telegram_bot_token: str | None = None
    telegram_user_id: str | None = None
    telegram_short_name: str | None = None

    # Signal CDN encrypted auto-upload options
    signal_upload: bool = False
    signal_uuid: str | None = None
    signal_password: str | None = None


class BaseTarget(ABC):
    """Implement this class to add a new destination platform (e.g. LINE, Discord, iMessage)."""

    name: str = ""
    display_name: str = ""
    description: str = ""

    @abstractmethod
    async def export(
        self,
        pack: StickerPack,
        downloaded_items: list[tuple[StickerItem, Path]],
        output_dir: Path,
        options: TargetOptions,
        on_progress: ProgressCallback | None = None,
    ) -> TargetExportResult:
        """Convert downloaded stickers and export artifacts / upload links for this target."""
