"""Mobile-first FastAPI backend for Sticker Bridge."""

from __future__ import annotations

import asyncio
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from sticker_bridge import __version__
from sticker_bridge.models import StickerPack, TargetExportResult
from sticker_bridge.registry import (
    convert_sticker_pack,
    fetch_sticker_pack,
    list_sources,
    list_targets,
)
from sticker_bridge.sources.local import SUPPORTED_EXTS, LocalSource
from sticker_bridge.targets.base import TargetOptions

STATIC_DIR = Path(__file__).parent / "static"
JOBS_ROOT = Path(os.getenv("JOBS_DIR", "work_jobs")).resolve()
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "3600"))

ALLOWED_PROXY_HOSTS = {
    "item.kakaocdn.net",
    "mk.kakaocdn.net",
    "t1.kakaocdn.net",
    "dn-api1-kage.kakao.com",
}


@dataclass
class ConversionJob:
    job_id: str
    created_at: float
    work_dir: Path
    status: str = "queued"  # queued | running | completed | failed
    stage: str = ""
    current: int = 0
    total: int = 0
    message: str = "準備中..."
    pack_title: str = ""
    results: dict[str, TargetExportResult] = field(default_factory=dict)
    error: str | None = None


_JOBS: dict[str, ConversionJob] = {}
_LOCAL_PACKS: dict[str, tuple[float, Path, StickerPack]] = {}


def _cleanup_expired() -> None:
    now = time.time()
    for jid in list(_JOBS.keys()):
        job = _JOBS[jid]
        if now - job.created_at > JOB_TTL_SECONDS and job.status in ("completed", "failed"):
            shutil.rmtree(job.work_dir, ignore_errors=True)
            _JOBS.pop(jid, None)
    for pid in list(_LOCAL_PACKS.keys()):
        created, pdir, _ = _LOCAL_PACKS[pid]
        if now - created > JOB_TTL_SECONDS:
            shutil.rmtree(pdir, ignore_errors=True)
            _LOCAL_PACKS.pop(pid, None)


app = FastAPI(
    title="Sticker Bridge",
    version=__version__,
    description="Mobile-first extensible sticker converter & uploader",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class FetchRequest(BaseModel):
    url: str = Field(..., min_length=1)
    source: str | None = None


class ConvertRequest(BaseModel):
    url: str | None = None
    local_pack_id: str | None = None
    source: str | None = None
    targets: list[str] = Field(default_factory=lambda: ["whatsapp"])
    selected_indices: list[int] | None = None
    title: str | None = None
    author: str | None = None
    force_static: bool = False
    default_emoji: str = "😊"

    telegram_upload: bool = False
    telegram_bot_token: str | None = None
    telegram_user_id: str | None = None
    telegram_short_name: str | None = None

    signal_upload: bool = False
    signal_uuid: str | None = None
    signal_password: str | None = None


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "sources": list_sources(),
        "targets": list_targets(),
        "server_credentials": {
            "telegram_configured": bool(
                os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_USER_ID")
            ),
            "signal_configured": bool(
                os.getenv("SIGNAL_UUID") and os.getenv("SIGNAL_PASSWORD")
            ),
        },
    }


@app.post("/api/fetch")
async def api_fetch(req: FetchRequest) -> dict[str, Any]:
    _cleanup_expired()
    try:
        pack = await fetch_sticker_pack(req.url, source_hint=req.source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"連線來源網站失敗：{exc}") from exc
    return pack.to_dict()


@app.post("/api/upload-local")
async def api_upload_local(
    files: list[UploadFile] = File(...),
    title: str = Form("My Stickers"),
    author: str = Form("Sticker Bridge"),
) -> dict[str, Any]:
    """Accept multiple images/GIFs/WebPs uploaded directly from a mobile phone."""
    _cleanup_expired()
    if not files:
        raise HTTPException(status_code=400, detail="請選擇至少一張圖片或動圖。")

    pack_id = f"up_{uuid.uuid4().hex[:10]}"
    pack_dir = JOBS_ROOT / "_uploads" / pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: list[Path] = []
    for idx, uf in enumerate(files, start=1):
        suffix = Path(uf.filename or f"img_{idx}.png").suffix.lower() or ".png"
        if suffix not in SUPPORTED_EXTS:
            continue
        dest = pack_dir / f"{idx:03d}{suffix}"
        content = await uf.read()
        if not content:
            continue
        dest.write_bytes(content)
        saved_paths.append(dest)

    if not saved_paths:
        shutil.rmtree(pack_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="沒有支援的圖片格式（支援 PNG / WebP / GIF / JPG / APNG）。")

    pack = LocalSource.build_pack_from_paths(
        saved_paths,
        title=title.strip() or "My Stickers",
        author=author.strip() or "Sticker Bridge",
        pack_id=pack_id,
    )
    # Attach preview URLs served from local upload endpoint
    for item in pack.stickers:
        if item.local_path:
            item.preview_url = f"/api/local-preview/{pack_id}/{item.local_path.name}"

    _LOCAL_PACKS[pack_id] = (time.time(), pack_dir, pack)
    return pack.to_dict()


@app.get("/api/local-preview/{pack_id}/{filename}")
async def api_local_preview(pack_id: str, filename: str) -> FileResponse:
    entry = _LOCAL_PACKS.get(pack_id)
    if not entry:
        raise HTTPException(status_code=404, detail="找不到已上傳的圖片。")
    _, pack_dir, _ = entry
    safe_name = Path(filename).name
    target = pack_dir / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="檔案不存在。")
    return FileResponse(target)


@app.get("/api/proxy-image")
async def api_proxy_image(url: str = Query(...)) -> Response:
    """Safely proxy allowlisted CDN sticker previews for mobile browsers."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ALLOWED_PROXY_HOSTS:
        raise HTTPException(status_code=403, detail="不允許代理此網域的圖片。")

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://e.kakao.com/"},
            follow_redirects=True,
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="無法載入預覽圖片。")

    content_type = resp.headers.get("content-type", "image/webp")
    return Response(
        content=resp.content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/convert")
async def api_convert(req: ConvertRequest) -> dict[str, Any]:
    _cleanup_expired()
    if not req.targets:
        raise HTTPException(status_code=400, detail="請至少選擇一個目標平台。")

    pack: StickerPack | None = None
    if req.local_pack_id:
        entry = _LOCAL_PACKS.get(req.local_pack_id)
        if not entry:
            raise HTTPException(status_code=404, detail="本機上傳貼圖已過期，請重新上傳。")
        pack = entry[2]
    elif req.url:
        try:
            pack = await fetch_sticker_pack(req.url, source_hint=req.source)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        raise HTTPException(status_code=400, detail="請提供貼圖網址或上傳圖片。")

    job_id = uuid.uuid4().hex[:12]
    work_dir = JOBS_ROOT / job_id
    work_dir.mkdir(parents=True, exist_ok=True)

    job = ConversionJob(
        job_id=job_id,
        created_at=time.time(),
        work_dir=work_dir,
        status="running",
        pack_title=req.title or pack.title,
        message="開始下載與轉換貼圖...",
    )
    _JOBS[job_id] = job

    options = TargetOptions(
        title=req.title,
        author=req.author,
        force_static=req.force_static,
        default_emoji=req.default_emoji or "😊",
        telegram_upload=req.telegram_upload,
        telegram_bot_token=req.telegram_bot_token,
        telegram_user_id=req.telegram_user_id,
        telegram_short_name=req.telegram_short_name,
        signal_upload=req.signal_upload,
        signal_uuid=req.signal_uuid,
        signal_password=req.signal_password,
    )

    async def _run_job() -> None:
        def _progress(stage: str, current: int, total: int, msg: str) -> None:
            job.stage = stage
            job.current = current
            job.total = total
            job.message = msg

        try:
            results = await convert_sticker_pack(
                pack=pack,
                target_names=req.targets,
                output_dir=work_dir,
                options=options,
                selected_indices=req.selected_indices,
                on_progress=_progress,
            )
            job.results = results
            job.status = "completed"
            job.message = "轉換完成！"
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.message = f"轉換失敗：{exc}"

    asyncio.create_task(_run_job())
    return {"job_id": job_id, "status": job.status}


@app.get("/api/jobs/{job_id}")
async def api_job_status(job_id: str) -> dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此轉換任務（可能已過期）。")

    serialized_results: dict[str, Any] = {}
    for t_name, res in job.results.items():
        serialized_results[t_name] = {
            "target": res.target,
            "success": res.success,
            "sticker_count": res.sticker_count,
            "is_animated": res.is_animated,
            "warnings": res.warnings,
            "error": res.error,
            "stats": res.stats,
            "artifacts": [
                {
                    "label": a.label,
                    "filename": a.filename,
                    "mime_type": a.mime_type,
                    "size_bytes": a.size_bytes,
                    "kind": a.kind,
                    "download_url": f"/api/download/{job_id}/{a.filename}",
                }
                for a in res.artifacts
            ],
            "links": [
                {
                    "label": ln.label,
                    "url": ln.url,
                    "deep_link": ln.deep_link,
                }
                for ln in res.links
            ],
        }

    return {
        "job_id": job.job_id,
        "status": job.status,
        "stage": job.stage,
        "current": job.current,
        "total": job.total,
        "message": job.message,
        "pack_title": job.pack_title,
        "error": job.error,
        "results": serialized_results,
    }


@app.get("/api/download/{job_id}/{filename}")
async def api_download(job_id: str, filename: str) -> FileResponse:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="下載連結已過期。")
    safe_name = Path(filename).name
    target_path = job.work_dir / safe_name
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="找不到檔案。")
    media_type = (
        "application/octet-stream"
        if safe_name.endswith(".wastickers")
        else "application/zip"
    )
    return FileResponse(
        path=target_path,
        filename=safe_name,
        media_type=media_type,
    )


# Mount PWA static assets and root page
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")
