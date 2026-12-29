"""Telegram target exporter (VP9 WebM / WebP ZIP + Bot API one-click publish)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import zipfile
from pathlib import Path

import httpx

from sticker_bridge.media.converter import (
    TELEGRAM_VIDEO_MAX_BYTES,
    EncodedSticker,
    encode_telegram_sticker,
)
from sticker_bridge.models import (
    ExportArtifact,
    ExportLink,
    StickerItem,
    StickerPack,
    TargetExportResult,
)
from sticker_bridge.targets.base import BaseTarget, ProgressCallback, TargetOptions

TG_API_BASE = "https://api.telegram.org"
TG_MAX_STICKERS_PER_CREATE = 50


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return cleaned[:48] or "stickers"


def _build_tg_short_name(base: str, bot_username: str, unique_suffix: str | None = None) -> str:
    """Build a valid Telegram sticker set short name ending in `_by_<bot_username>`."""
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", base.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    if not slug or not slug[0].isalpha():
        slug = f"sb_{slug}"
    tail = f"_by_{bot_username}"
    suffix = f"_{unique_suffix}" if unique_suffix else ""
    max_slug_len = max(4, 64 - len(tail) - len(suffix))
    return f"{slug[:max_slug_len].rstrip('_')}{suffix}{tail}"


class TelegramTarget(BaseTarget):
    name = "telegram"
    display_name = "Telegram"
    description = "512px VP9 透明 WebM 動態貼圖 + 支援 Bot API 一鍵上架生成 t.me 連結"

    async def export(
        self,
        pack: StickerPack,
        downloaded_items: list[tuple[StickerItem, Path]],
        output_dir: Path,
        options: TargetOptions,
        on_progress: ProgressCallback | None = None,
    ) -> TargetExportResult:
        tg_dir = output_dir / "telegram"
        tg_dir.mkdir(parents=True, exist_ok=True)
        title = (options.title or pack.title or "Sticker Pack").strip()[:64]
        safe_slug = _safe_filename(pack.pack_id)

        warnings: list[str] = []
        total = len(downloaded_items)
        max_workers = int(os.getenv("MAX_WORKERS") or min(4, os.cpu_count() or 2))
        sem = asyncio.Semaphore(max(1, max_workers))
        completed = 0

        async def _encode_one(idx: int, item: StickerItem, src_path: Path) -> tuple[int, StickerItem, EncodedSticker]:
            nonlocal completed
            async with sem:
                res = await asyncio.to_thread(
                    encode_telegram_sticker,
                    src_path,
                    tg_dir,
                    f"{idx:02d}",
                    options.force_static,
                )
                completed += 1
                if on_progress:
                    on_progress(self.name, completed, total, f"Telegram VP9 轉檔中 ({completed}/{total})")
                return idx, item, res

        triples = await asyncio.gather(
            *(_encode_one(idx, item, src_path) for idx, (item, src_path) in enumerate(downloaded_items, start=1))
        )
        triples.sort(key=lambda t: t[0])
        encoded: list[tuple[StickerItem, EncodedSticker]] = []
        for idx, item, res in triples:
            if res.is_animated and res.size_bytes > TELEGRAM_VIDEO_MAX_BYTES:
                warnings.append(
                    f"第 {idx} 張貼圖大小為 {res.size_bytes // 1024} KB，超出 Telegram 256 KB 上限。"
                )
            encoded.append((item, res))

        if not encoded:
            return TargetExportResult(target=self.name, success=False, error="沒有可轉換的貼圖。")

        any_anim = any(e.is_animated for _, e in encoded)

        # Package ZIP
        zip_name = f"{safe_slug}_telegram.zip"
        zip_path = output_dir / zip_name
        readme_text = (
            f"Telegram Sticker Pack: {title}\n"
            f"Stickers: {len(encoded)}\n\n"
            "手動匯入方法：\n"
            "1. 在 Telegram 搜尋並打開 @Stickers\n"
            "2. 輸入 /newvideo（動態 WebM）或 /newpack（靜態 WebP）\n"
            "3. 依指示以「檔案 (File)」方式逐張上傳此壓縮包內的貼圖。\n"
        )
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README_IMPORT.txt", readme_text.encode("utf-8"))
            for _, enc in encoded:
                zf.write(enc.path, arcname=enc.path.name)

        artifacts = [
            ExportArtifact(
                label="下載 Telegram 貼圖壓縮包 (.zip)",
                filename=zip_name,
                path=zip_path,
                mime_type="application/zip",
                size_bytes=zip_path.stat().st_size,
                kind="zip",
            )
        ]
        links: list[ExportLink] = []

        # Optional Bot API one-click publish
        bot_token = (options.telegram_bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        user_id = (options.telegram_user_id or os.getenv("TELEGRAM_USER_ID") or "").strip()

        if options.telegram_upload:
            if not bot_token or not user_id:
                warnings.append(
                    "已勾選 Telegram 一鍵上架，但未填寫 Bot Token 或 User ID，僅產生離線 ZIP 檔案。"
                )
            else:
                try:
                    if on_progress:
                        on_progress(self.name, total, total, "正在透過 Telegram Bot API 建立貼圖包...")
                    short_name = await self._publish_via_bot_api(
                        bot_token=bot_token,
                        user_id=int(user_id),
                        title=title,
                        base_slug=options.telegram_short_name or safe_slug,
                        encoded_items=encoded,
                        default_emoji=options.default_emoji or "😊",
                    )
                    links.append(
                        ExportLink(
                            label="喺 Telegram 直接加入貼圖包",
                            url=f"https://t.me/addstickers/{short_name}",
                            deep_link=f"tg://addstickers?set={short_name}",
                        )
                    )
                except Exception as exc:
                    warnings.append(f"Telegram Bot API 上架失敗（仍可下載 ZIP 手動匯入）：{exc}")

        max_kb = round(max(e.size_bytes for _, e in encoded) / 1024, 1)
        avg_kb = round(sum(e.size_bytes for _, e in encoded) / len(encoded) / 1024, 1)

        return TargetExportResult(
            target=self.name,
            success=True,
            sticker_count=len(encoded),
            is_animated=any_anim,
            artifacts=artifacts,
            links=links,
            warnings=warnings,
            stats={
                "max_kb": max_kb,
                "avg_kb": avg_kb,
                "format": "VP9 WebM 512px" if any_anim else "Static WebP 512px",
            },
        )

    async def _publish_via_bot_api(
        self,
        bot_token: str,
        user_id: int,
        title: str,
        base_slug: str,
        encoded_items: list[tuple[StickerItem, EncodedSticker]],
        default_emoji: str,
    ) -> str:
        """Create a Telegram sticker set via Bot API >= 7.2 (InputSticker with format)."""
        async with httpx.AsyncClient(timeout=60.0) as client:
            me_resp = await client.get(f"{TG_API_BASE}/bot{bot_token}/getMe")
            me_data = me_resp.json()
            if not me_data.get("ok"):
                raise RuntimeError(me_data.get("description") or "無法驗證 Bot Token")
            bot_username = me_data["result"]["username"]

            # Upload sticker files first to obtain reusable file_ids
            input_stickers: list[dict] = []
            for item, enc in encoded_items:
                fmt = "video" if enc.is_animated else "static"
                with enc.path.open("rb") as fh:
                    up_resp = await client.post(
                        f"{TG_API_BASE}/bot{bot_token}/uploadStickerFile",
                        data={
                            "user_id": str(user_id),
                            "sticker_format": fmt,
                        },
                        files={"sticker": (enc.path.name, fh, enc.mime_type)},
                    )
                up_data = up_resp.json()
                if not up_data.get("ok"):
                    raise RuntimeError(
                        f"上傳第 {item.index} 張貼圖失敗：{up_data.get('description')}"
                    )
                file_id = up_data["result"]["file_id"]
                input_stickers.append(
                    {
                        "sticker": file_id,
                        "format": fmt,
                        "emoji_list": [item.emoji or default_emoji],
                    }
                )

            # Create sticker set (retry with random suffix if name is already taken)
            short_name = _build_tg_short_name(base_slug, bot_username)
            first_batch = input_stickers[:TG_MAX_STICKERS_PER_CREATE]

            create_resp = await client.post(
                f"{TG_API_BASE}/bot{bot_token}/createNewStickerSet",
                json={
                    "user_id": user_id,
                    "name": short_name,
                    "title": title[:64],
                    "stickers": first_batch,
                },
            )
            create_data = create_resp.json()
            if not create_data.get("ok"):
                desc = str(create_data.get("description") or "")
                if "STICKERSET_INVALID" in desc or "name is already occupied" in desc.lower():
                    short_name = _build_tg_short_name(
                        base_slug, bot_username, unique_suffix=secrets.token_hex(3)
                    )
                    create_resp = await client.post(
                        f"{TG_API_BASE}/bot{bot_token}/createNewStickerSet",
                        json={
                            "user_id": user_id,
                            "name": short_name,
                            "title": title[:64],
                            "stickers": first_batch,
                        },
                    )
                    create_data = create_resp.json()

            if not create_data.get("ok"):
                raise RuntimeError(create_data.get("description") or "createNewStickerSet 失敗")

            # Add any remaining stickers (> 50)
            for extra in input_stickers[TG_MAX_STICKERS_PER_CREATE:]:
                add_resp = await client.post(
                    f"{TG_API_BASE}/bot{bot_token}/addStickerToSet",
                    json={
                        "user_id": user_id,
                        "name": short_name,
                        "sticker": extra,
                    },
                )
                add_data = add_resp.json()
                if not add_data.get("ok"):
                    raise RuntimeError(add_data.get("description") or "addStickerToSet 失敗")

            return short_name
