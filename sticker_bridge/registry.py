"""Central pluggable registry for Source adapters and Target exporters.

To add a new source platform later (e.g. LINE, WeChat, Naver OGQ, Discord):
  1. Subclass `BaseSource` in `sticker_bridge/sources/<platform>.py`.
  2. Call `register_source(YourSource())` below.
Everything else (Web UI, API, CLI, all targets) picks it up automatically!
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Iterable

import httpx

from sticker_bridge.models import StickerItem, StickerPack, TargetExportResult
from sticker_bridge.sources import BaseSource, KakaoSource, LocalSource
from sticker_bridge.targets import (
    BaseTarget,
    ProgressCallback,
    SignalTarget,
    TargetOptions,
    TelegramTarget,
    WhatsAppTarget,
)

SOURCES: dict[str, BaseSource] = {}
TARGETS: dict[str, BaseTarget] = {}


def register_source(source: BaseSource) -> None:
    SOURCES[source.name] = source


def register_target(target: BaseTarget) -> None:
    TARGETS[target.name] = target


def list_sources() -> list[dict]:
    return [
        {
            "name": s.name,
            "display_name": s.display_name,
            "description": s.description,
            "url_examples": s.url_examples,
        }
        for s in SOURCES.values()
    ]


def list_targets() -> list[dict]:
    return [
        {
            "name": t.name,
            "display_name": t.display_name,
            "description": t.description,
        }
        for t in TARGETS.values()
    ]


def resolve_source(query: str, source_hint: str | None = None) -> BaseSource:
    if source_hint:
        src = SOURCES.get(source_hint.lower())
        if not src:
            raise ValueError(f"不支援的來源平台：{source_hint}")
        return src
    for src in SOURCES.values():
        if src.can_handle(query):
            return src
    supported = ", ".join(s.display_name for s in SOURCES.values())
    raise ValueError(f"未能識別此連結或路徑。目前支援來源：{supported}")


async def fetch_sticker_pack(query: str, source_hint: str | None = None) -> StickerPack:
    source = resolve_source(query, source_hint=source_hint)
    async with httpx.AsyncClient(timeout=30.0) as client:
        return await source.fetch_pack(query, client)


async def convert_sticker_pack(
    pack: StickerPack,
    target_names: Iterable[str],
    output_dir: Path,
    options: TargetOptions | None = None,
    selected_indices: list[int] | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict[str, TargetExportResult]:
    """Download selected stickers from `pack` and export them to all requested targets."""
    opts = options or TargetOptions()
    source = SOURCES.get(pack.source)
    if not source:
        raise ValueError(f"找不到來源處理器：{pack.source}")

    selected_set = set(selected_indices) if selected_indices else None
    items = [
        item for item in pack.stickers if selected_set is None or item.index in selected_set
    ]
    if not items:
        raise ValueError("請至少選擇一張貼圖。")

    raw_dir = output_dir / "_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Download stickers concurrently (bounded to 6 parallel requests)
    downloaded: list[tuple[StickerItem, Path]] = []
    sem = asyncio.Semaphore(6)
    done_count = 0

    async with httpx.AsyncClient(timeout=45.0) as client:
        async def _dl(item: StickerItem) -> tuple[StickerItem, Path]:
            nonlocal done_count
            async with sem:
                path = await source.download_sticker(
                    item, raw_dir, client, prefer_animated=not opts.force_static
                )
                done_count += 1
                if on_progress:
                    on_progress(
                        "download",
                        done_count,
                        len(items),
                        f"正在下載貼圖原檔 ({done_count}/{len(items)})",
                    )
                return item, path

        downloaded = list(await asyncio.gather(*(_dl(it) for it in items)))

    # Keep original sticker order
    downloaded.sort(key=lambda pair: pair[0].index)

    results: dict[str, TargetExportResult] = {}
    for t_name in target_names:
        target = TARGETS.get(t_name.lower())
        if not target:
            results[t_name] = TargetExportResult(
                target=t_name,
                success=False,
                error=f"不支援的目標平台：{t_name}",
            )
            continue
        try:
            results[t_name] = await target.export(
                pack=pack,
                downloaded_items=downloaded,
                output_dir=output_dir,
                options=opts,
                on_progress=on_progress,
            )
        except Exception as exc:
            results[t_name] = TargetExportResult(
                target=t_name,
                success=False,
                error=str(exc),
            )

    return results


# Register built-in sources & targets
register_source(KakaoSource())
register_source(LocalSource())

register_target(WhatsAppTarget())
register_target(TelegramTarget())
register_target(SignalTarget())
