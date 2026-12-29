"""Kakao Emoticon Store (e.kakao.com) source adapter."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

from sticker_bridge.models import StickerItem, StickerPack
from sticker_bridge.sources.base import BaseSource

_KAKAO_HOSTS = {"e.kakao.com", "emoticon.kakao.com", "m.e.kakao.com"}
_SLUG_RE = re.compile(r"/t/([A-Za-z0-9_-]+)")


class KakaoSource(BaseSource):
    """Fetches public preview images (animated WebP & static PNG) from e.kakao.com."""

    name = "kakao"
    display_name = "KakaoTalk Emoticon Store"
    description = "支援 e.kakao.com/t/... 貼圖連結（自動抓取動態 WebP 預覽圖）"
    url_examples = [
        "https://e.kakao.com/t/mangomee-meme-collection",
        "https://emoticon.kakao.com/items/...",
    ]

    def can_handle(self, query: str) -> bool:
        q = query.strip()
        if not q:
            return False
        parsed = urlparse(q)
        if parsed.scheme in ("http", "https"):
            return (parsed.hostname or "").lower() in _KAKAO_HOSTS
        # Allow explicit prefix `kakao:<slug>`
        if q.lower().startswith("kakao:"):
            return True
        return False

    async def _resolve_slug(self, query: str, client: httpx.AsyncClient) -> str:
        q = query.strip()
        if q.lower().startswith("kakao:"):
            return q.split(":", 1)[1].strip().strip("/")

        parsed = urlparse(q)
        match = _SLUG_RE.search(parsed.path)
        if match:
            return match.group(1)

        # Follow share links (e.g. emoticon.kakao.com/items/...) to find /t/<slug>
        resp = await client.get(q, headers=self.download_headers(), follow_redirects=True)
        resp.raise_for_status()
        final_match = _SLUG_RE.search(str(resp.url))
        if final_match:
            return final_match.group(1)

        # Fallback: inspect HTML for /t/<slug> canonical URL
        html_match = re.search(r"https://e\.kakao\.com/t/([A-Za-z0-9_-]+)", resp.text)
        if html_match:
            return html_match.group(1)

        raise ValueError(f"無法從連結解析 Kakao 貼圖代碼：{query}")

    async def fetch_pack(self, query: str, client: httpx.AsyncClient) -> StickerPack:
        slug = await self._resolve_slug(query, client)
        page_url = f"https://e.kakao.com/t/{slug}"
        api_url = f"https://e.kakao.com/api/items/{slug}"

        headers = {
            **self.download_headers(),
            "Accept": "application/json",
            "Referer": page_url,
        }
        resp = await client.get(api_url, headers=headers, follow_redirects=True)
        if resp.status_code == 404:
            raise ValueError(f"搵唔到呢套 Kakao 貼圖：{slug}")
        resp.raise_for_status()

        data = resp.json()
        hero = data.get("hero") or {}
        creator = data.get("creator") or {}
        contents = data.get("contents") or {}
        raw_items = contents.get("items") or []

        if not raw_items:
            raise ValueError(f"呢套 Kakao 貼圖（{slug}）暫時冇公開預覽圖片。")

        title = (hero.get("title") or hero.get("titleKo") or slug).strip()
        author = (creator.get("name") or data.get("copyright") or "Kakao Creator").strip()
        cover_url = hero.get("imageUrl") or contents.get("mainThumbnailUrl")

        stickers: list[StickerItem] = []
        any_animated = False
        for idx, raw in enumerate(raw_items, start=1):
            animated_url = raw.get("animatedUrl")
            static_url = raw.get("thumbnailUrl")
            is_anim = bool(animated_url)
            if is_anim:
                any_animated = True
            stickers.append(
                StickerItem(
                    index=idx,
                    id=f"{slug}_{idx:02d}",
                    preview_url=animated_url or static_url,
                    static_url=static_url,
                    animated_url=animated_url,
                    is_animated=is_anim,
                    width=int(raw.get("width") or 360),
                    height=int(raw.get("height") or 360),
                )
            )

        return StickerPack(
            source=self.name,
            pack_id=slug,
            title=title,
            author=author,
            source_url=page_url,
            is_animated=any_animated,
            cover_url=cover_url,
            stickers=stickers,
            metadata={
                "copyright": data.get("copyright"),
                "cover_static_url": contents.get("mainThumbnailUrl"),
                "is_mini": bool(contents.get("isMini")),
                "is_big": bool(contents.get("isBig")),
                "is_sound": bool(contents.get("isSound")),
                "price": hero.get("price"),
            },
        )
