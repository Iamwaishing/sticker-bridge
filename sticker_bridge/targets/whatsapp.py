"""WhatsApp target exporter (.wastickers + 512x512 WebP ZIP)."""

from __future__ import annotations

import asyncio
import os
import re
import zipfile
from pathlib import Path

from sticker_bridge.media.converter import (
    WHATSAPP_ANIM_MAX_BYTES,
    WHATSAPP_STATIC_MAX_BYTES,
    EncodedSticker,
    encode_whatsapp_sticker,
    encode_whatsapp_tray,
)
from sticker_bridge.models import ExportArtifact, StickerItem, StickerPack, TargetExportResult
from sticker_bridge.targets.base import BaseTarget, ProgressCallback, TargetOptions

WHATSAPP_MAX_PER_PACK = 30
WHATSAPP_MIN_PER_PACK = 3


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return cleaned[:48] or "stickers"


class WhatsAppTarget(BaseTarget):
    name = "whatsapp"
    display_name = "WhatsApp"
    description = "512×512 動態／靜態 WebP + 手機一鍵匯入 .wastickers 貼圖包"

    async def export(
        self,
        pack: StickerPack,
        downloaded_items: list[tuple[StickerItem, Path]],
        output_dir: Path,
        options: TargetOptions,
        on_progress: ProgressCallback | None = None,
    ) -> TargetExportResult:
        wa_dir = output_dir / "whatsapp"
        wa_dir.mkdir(parents=True, exist_ok=True)
        title = (options.title or pack.title or "Sticker Pack").strip()[:64]
        author = (options.author or pack.author or "Sticker Bridge").strip()[:64]
        safe_slug = _safe_filename(pack.pack_id)

        warnings: list[str] = []
        total = len(downloaded_items)
        max_workers = int(os.getenv("MAX_WORKERS") or min(4, os.cpu_count() or 2))
        sem = asyncio.Semaphore(max(1, max_workers))
        completed = 0

        async def _encode_one(idx: int, src_path: Path) -> tuple[int, EncodedSticker]:
            nonlocal completed
            async with sem:
                dest = wa_dir / f"{idx:02d}.webp"
                res = await asyncio.to_thread(
                    encode_whatsapp_sticker, src_path, dest, options.force_static
                )
                completed += 1
                if on_progress:
                    on_progress(self.name, completed, total, f"WhatsApp 轉檔中 ({completed}/{total})")
                return idx, res

        pairs = await asyncio.gather(
            *(_encode_one(idx, src_path) for idx, (_, src_path) in enumerate(downloaded_items, start=1))
        )
        pairs.sort(key=lambda p: p[0])
        encoded: list[EncodedSticker] = []
        for idx, res in pairs:
            limit = WHATSAPP_ANIM_MAX_BYTES if res.is_animated else WHATSAPP_STATIC_MAX_BYTES
            if res.size_bytes > limit:
                warnings.append(
                    f"第 {idx} 張貼圖大小為 {res.size_bytes // 1024} KB，略高於 WhatsApp 建議上限。"
                )
            encoded.append(res)

        if not encoded:
            return TargetExportResult(target=self.name, success=False, error="沒有可轉換的貼圖。")

        # Generate 96x96 tray icon from the pack cover (matching what is shown on the web UI)
        tray_path = wa_dir / "tray.png"
        tray_src = downloaded_items[0][1]
        cover_url = (pack.metadata.get("cover_static_url") if pack.metadata else None) or pack.cover_url
        if cover_url and str(cover_url).startswith(("http://", "https://")):
            try:
                import httpx

                async with httpx.AsyncClient(timeout=20.0) as client:
                    c_resp = await client.get(
                        str(cover_url),
                        headers={"User-Agent": "Mozilla/5.0", "Referer": pack.source_url or "https://e.kakao.com/"},
                        follow_redirects=True,
                    )
                    if c_resp.status_code == 200 and c_resp.content:
                        cover_raw = wa_dir / "_cover_raw"
                        cover_raw.write_bytes(c_resp.content)
                        tray_src = cover_raw
            except Exception:
                pass
        await asyncio.to_thread(encode_whatsapp_tray, tray_src, tray_path)

        any_anim = any(e.is_animated for e in encoded)
        any_static = any(not e.is_animated for e in encoded)
        if any_anim and any_static:
            warnings.append(
                "偵測到貼圖包同時包含動態及靜態圖，WhatsApp 規定同一貼圖包必須統一類型；建議勾選「只轉靜態」或分開選取。"
            )

        if len(encoded) < WHATSAPP_MIN_PER_PACK:
            warnings.append(
                f"WhatsApp 貼圖包最少需要 {WHATSAPP_MIN_PER_PACK} 張貼圖（目前只選了 {len(encoded)} 張）。"
            )

        artifacts: list[ExportArtifact] = []

        # Build .wastickers package(s) — max 30 stickers per pack
        chunks = [
            encoded[i : i + WHATSAPP_MAX_PER_PACK]
            for i in range(0, len(encoded), WHATSAPP_MAX_PER_PACK)
        ]
        for part_idx, chunk in enumerate(chunks, start=1):
            suffix = f"_part{part_idx}" if len(chunks) > 1 else ""
            pack_title = f"{title} ({part_idx}/{len(chunks)})" if len(chunks) > 1 else title
            wastickers_name = f"{safe_slug}{suffix}.wastickers"
            wastickers_path = output_dir / wastickers_name

            with zipfile.ZipFile(wastickers_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("title.txt", (pack_title + "\n").encode("utf-8"))
                zf.writestr("author.txt", (author + "\n").encode("utf-8"))
                zf.write(tray_path, arcname="cover.png")
                for s_idx, enc in enumerate(chunk, start=1):
                    zf.write(enc.path, arcname=f"{s_idx:02d}.webp")

            label = (
                f"下載 WhatsApp 貼圖包 Part {part_idx} (.wastickers)"
                if len(chunks) > 1
                else "下載 WhatsApp 貼圖包 (.wastickers)"
            )
            artifacts.append(
                ExportArtifact(
                    label=label,
                    filename=wastickers_name,
                    path=wastickers_path,
                    mime_type="application/octet-stream",
                    size_bytes=wastickers_path.stat().st_size,
                    kind="wastickers",
                )
            )

        # Also provide raw WebP ZIP for backup / manual import
        zip_name = f"{safe_slug}_whatsapp_webp.zip"
        zip_path = output_dir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(tray_path, arcname="tray.png")
            for idx, enc in enumerate(encoded, start=1):
                zf.write(enc.path, arcname=f"{idx:02d}.webp")

        artifacts.append(
            ExportArtifact(
                label="下載全部 WebP 原檔 (.zip)",
                filename=zip_name,
                path=zip_path,
                mime_type="application/zip",
                size_bytes=zip_path.stat().st_size,
                kind="zip",
            )
        )

        max_kb = round(max(e.size_bytes for e in encoded) / 1024, 1)
        avg_kb = round(sum(e.size_bytes for e in encoded) / len(encoded) / 1024, 1)

        return TargetExportResult(
            target=self.name,
            success=True,
            sticker_count=len(encoded),
            is_animated=any_anim,
            artifacts=artifacts,
            warnings=warnings,
            stats={
                "packs": len(chunks),
                "max_kb": max_kb,
                "avg_kb": avg_kb,
                "format": "Animated WebP 512×512" if any_anim else "Static WebP 512×512",
            },
        )
