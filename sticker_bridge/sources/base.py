"""Abstract base class for pluggable sticker source adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import httpx

from sticker_bridge.models import StickerItem, StickerPack


class BaseSource(ABC):
    """Implement this class to add a new source platform (e.g. LINE, WeChat, OGQ)."""

    name: str = ""
    display_name: str = ""
    description: str = ""
    url_examples: list[str] = []

    @abstractmethod
    def can_handle(self, query: str) -> bool:
        """Return True if this source adapter can parse the given URL or identifier."""

    @abstractmethod
    async def fetch_pack(self, query: str, client: httpx.AsyncClient) -> StickerPack:
        """Fetch sticker pack metadata and sticker item URLs."""

    async def download_sticker(
        self,
        item: StickerItem,
        dest_dir: Path,
        client: httpx.AsyncClient,
        prefer_animated: bool = True,
    ) -> Path:
        """Download a single sticker to disk and return the local file path."""
        if item.local_path and item.local_path.exists():
            return item.local_path

        url = (
            (item.animated_url or item.static_url or item.preview_url)
            if prefer_animated
            else (item.static_url or item.preview_url or item.animated_url)
        )
        if not url:
            raise ValueError(f"Sticker #{item.index} has no downloadable URL")

        resp = await client.get(url, headers=self.download_headers(), follow_redirects=True)
        resp.raise_for_status()

        ext = _guess_extension(resp.headers.get("content-type", ""), resp.content)
        out_path = dest_dir / f"raw_{item.index:03d}{ext}"
        out_path.write_bytes(resp.content)
        return out_path

    def download_headers(self) -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Mobile Safari/537.36"
            )
        }


def _guess_extension(content_type: str, data: bytes) -> str:
    if data.startswith(b"RIFF") and b"WEBP" in data[:16]:
        return ".webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    ct = content_type.lower()
    if "webp" in ct:
        return ".webp"
    if "png" in ct:
        return ".png"
    if "gif" in ct:
        return ".gif"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    return ".bin"
