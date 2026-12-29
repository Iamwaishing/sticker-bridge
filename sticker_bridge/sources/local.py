"""Local directory / uploaded files source adapter."""

from __future__ import annotations

from pathlib import Path
import httpx
from PIL import Image

from sticker_bridge.models import StickerItem, StickerPack
from sticker_bridge.sources.base import BaseSource

SUPPORTED_EXTS = {".webp", ".png", ".gif", ".jpg", ".jpeg", ".apng"}


class LocalSource(BaseSource):
    """Loads stickers from a local directory of images/GIFs/WebPs/APNGs."""

    name = "local"
    display_name = "本地圖片 / 動圖資料夾"
    description = "支援本機資料夾或手機相簿直接上傳 PNG / WebP / GIF / APNG"
    url_examples = ["/path/to/stickers"]

    def can_handle(self, query: str) -> bool:
        p = Path(query.strip()).expanduser()
        return p.exists() and (p.is_dir() or p.suffix.lower() in SUPPORTED_EXTS)

    async def fetch_pack(self, query: str, client: httpx.AsyncClient) -> StickerPack:
        p = Path(query.strip()).expanduser().resolve()
        if p.is_file():
            files = [p]
            title = p.stem
        else:
            files = sorted(
                f for f in p.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
            )
            title = p.name

        if not files:
            raise ValueError(f"資料夾入面搵唔到支援嘅圖片檔：{p}")

        return self.build_pack_from_paths(files, title=title, author="Local Pack", source_url=str(p))

    @staticmethod
    def build_pack_from_paths(
        paths: list[Path],
        title: str = "My Stickers",
        author: str = "Sticker Bridge",
        pack_id: str = "local_pack",
        source_url: str = "local://upload",
    ) -> StickerPack:
        stickers: list[StickerItem] = []
        any_animated = False
        for idx, file_path in enumerate(paths, start=1):
            is_anim = False
            width, height = 0, 0
            try:
                with Image.open(file_path) as im:
                    width, height = im.size
                    is_anim = bool(getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1)
            except Exception:
                pass
            if is_anim:
                any_animated = True
            stickers.append(
                StickerItem(
                    index=idx,
                    id=f"{pack_id}_{idx:02d}",
                    local_path=file_path,
                    is_animated=is_anim,
                    width=width,
                    height=height,
                )
            )
        return StickerPack(
            source="local",
            pack_id=pack_id,
            title=title,
            author=author,
            source_url=source_url,
            is_animated=any_animated,
            stickers=stickers,
        )
