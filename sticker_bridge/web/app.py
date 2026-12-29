"""Mobile-first FastAPI backend for Sticker Bridge."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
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
SESSION_COOKIE_NAME = "sb_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600  # 30 days

ALLOWED_PROXY_HOSTS = {
    "item.kakaocdn.net",
    "mk.kakaocdn.net",
    "t1.kakaocdn.net",
    "dn-api1-kage.kakao.com",
}


# ---------------------------------------------------------------------------
# Stateless HMAC-signed App Password Lock (survives Render sleep/wake cycles)
# ---------------------------------------------------------------------------

def _get_app_password() -> str:
    return (os.getenv("APP_PASSWORD") or "").strip()


def _is_signal_enabled() -> bool:
    return (os.getenv("ENABLE_SIGNAL") or "").strip().lower() in ("1", "true", "yes")


def _is_telegram_enabled() -> bool:
    return (os.getenv("ENABLE_TELEGRAM") or "").strip().lower() in ("1", "true", "yes")


def _is_target_enabled(target_name: str) -> bool:
    t = target_name.lower()
    if t == "signal":
        return _is_signal_enabled()
    if t == "telegram":
        return _is_telegram_enabled()
    return True


def _sign_session(expiry_ts: int, secret: str) -> str:
    sig = hmac.new(
        secret.encode("utf-8"),
        f"sb_auth_v1:{expiry_ts}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{expiry_ts}.{sig}"


def _verify_session(cookie_val: str | None, secret: str) -> bool:
    if not cookie_val or "." not in cookie_val:
        return False
    exp_str, provided_sig = cookie_val.split(".", 1)
    try:
        expiry_ts = int(exp_str)
    except ValueError:
        return False
    if expiry_ts < int(time.time()):
        return False
    expected = _sign_session(expiry_ts, secret).split(".", 1)[1]
    return hmac.compare_digest(provided_sig, expected)


def _is_authenticated(request: Request) -> bool:
    secret = _get_app_password()
    if not secret:
        return True
    header_pw = request.headers.get("x-app-password", "")
    if header_pw and hmac.compare_digest(header_pw, secret):
        return True
    return _verify_session(request.cookies.get(SESSION_COOKIE_NAME), secret)


async def require_auth(request: Request) -> None:
    if not _is_authenticated(request):
        raise HTTPException(status_code=401, detail="請先輸入存取密碼解鎖。")


DOWNLOAD_TOKEN_TTL_SECONDS = 1800  # 30 minutes


def _sign_download_token(job_id: str, filename: str, expiry_ts: int, secret: str) -> str:
    msg = f"sb_dl_v1:{job_id}:{filename}:{expiry_ts}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{expiry_ts}.{sig}"


def _verify_download_token(token: str | None, job_id: str, filename: str, secret: str) -> bool:
    if not token or "." not in token:
        return False
    exp_str, provided_sig = token.split(".", 1)
    try:
        expiry_ts = int(exp_str)
    except ValueError:
        return False
    if expiry_ts < int(time.time()):
        return False
    expected = _sign_download_token(job_id, filename, expiry_ts, secret).split(".", 1)[1]
    return hmac.compare_digest(provided_sig, expected)


def _is_download_authorized(request: Request, job_id: str, filename: str, dl_token: str | None) -> bool:
    secret = _get_app_password()
    if not secret:
        return True
    if _is_authenticated(request):
        return True
    return _verify_download_token(dl_token, job_id, filename, secret)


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


class LoginRequest(BaseModel):
    password: str = Field(..., min_length=1)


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


def _get_build_sha() -> str:
    raw = (
        os.getenv("RAILWAY_GIT_COMMIT_SHA")
        or os.getenv("RENDER_GIT_COMMIT")
        or os.getenv("APP_BUILD_SHA")
        or ""
    ).strip()
    return raw[:7] if raw else ""


@app.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    active_targets = [t for t in list_targets() if _is_target_enabled(t["name"])]
    return {
        "status": "ok",
        "version": __version__,
        "build_sha": _get_build_sha(),
        "auth_required": bool(_get_app_password()),
        "authenticated": _is_authenticated(request),
        "telegram_enabled": _is_telegram_enabled(),
        "signal_enabled": _is_signal_enabled(),
        "sources": list_sources(),
        "targets": active_targets,
    }


@app.get("/api/check-update")
async def check_update(client_version: str | None = Query(default=None)) -> dict[str, Any]:
    """Compare loaded PWA version against live server version and GitHub main branch."""
    build_sha = _get_build_sha()
    client_outdated = bool(client_version and client_version.strip() != __version__)

    latest_sha = ""
    latest_message = ""
    repo_has_newer = False
    repo_check_ok = False
    repo = os.getenv("GITHUB_REPO", "Iamwaishing/sticker-bridge").strip()

    if repo:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(
                    f"https://api.github.com/repos/{repo}/commits/main",
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": f"StickerBridge/{__version__}",
                    },
                )
                if r.status_code == 200:
                    payload = r.json()
                    full_sha = str(payload.get("sha") or "")
                    latest_sha = full_sha[:7]
                    msg = str((payload.get("commit") or {}).get("message") or "")
                    latest_message = msg.splitlines()[0][:80] if msg else ""
                    repo_check_ok = True
                    if build_sha and latest_sha and build_sha != latest_sha:
                        repo_has_newer = True
        except Exception:
            pass

    return {
        "current_version": __version__,
        "build_sha": build_sha,
        "client_version": client_version or "",
        "client_outdated": client_outdated,
        "repo_check_ok": repo_check_ok,
        "repo_has_newer": repo_has_newer,
        "latest_sha": latest_sha,
        "latest_message": latest_message,
    }


@app.get("/api/auth/status")
async def auth_status(request: Request) -> dict[str, bool]:
    return {
        "auth_required": bool(_get_app_password()),
        "authenticated": _is_authenticated(request),
    }


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, request: Request, response: Response) -> dict[str, bool]:
    secret = _get_app_password()
    if not secret:
        return {"authenticated": True}
    if not hmac.compare_digest(req.password, secret):
        await asyncio.sleep(0.4)
        raise HTTPException(status_code=401, detail="密碼不正確，請重試。")

    expiry_ts = int(time.time()) + SESSION_TTL_SECONDS
    token = _sign_session(expiry_ts, secret)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return {"authenticated": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False}


@app.post("/api/fetch", dependencies=[Depends(require_auth)])
async def api_fetch(req: FetchRequest) -> dict[str, Any]:
    _cleanup_expired()
    try:
        pack = await fetch_sticker_pack(req.url, source_hint=req.source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"連線來源網站失敗：{exc}") from exc
    return pack.to_dict()


@app.post("/api/upload-local", dependencies=[Depends(require_auth)])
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
    for item in pack.stickers:
        if item.local_path:
            item.preview_url = f"/api/local-preview/{pack_id}/{item.local_path.name}"

    _LOCAL_PACKS[pack_id] = (time.time(), pack_dir, pack)
    return pack.to_dict()


@app.get("/api/local-preview/{pack_id}/{filename}", dependencies=[Depends(require_auth)])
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


@app.get("/api/proxy-image", dependencies=[Depends(require_auth)])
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
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.post("/api/convert", dependencies=[Depends(require_auth)])
async def api_convert(req: ConvertRequest) -> dict[str, Any]:
    _cleanup_expired()
    requested_targets = [t.lower() for t in req.targets if _is_target_enabled(t)]
    if not requested_targets:
        raise HTTPException(status_code=400, detail="請至少選擇一個已啟用的目標平台。")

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
        signal_upload=req.signal_upload if _is_signal_enabled() else False,
        signal_uuid=req.signal_uuid if _is_signal_enabled() else None,
        signal_password=req.signal_password if _is_signal_enabled() else None,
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
                target_names=requested_targets,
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


def _artifact_query(job_id: str, filename: str) -> str:
    secret = _get_app_password()
    if not secret:
        return ""
    exp = int(time.time()) + DOWNLOAD_TOKEN_TTL_SECONDS
    token = _sign_download_token(job_id, Path(filename).name, exp, secret)
    return f"?dl={token}"


@app.get("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
async def api_job_status(job_id: str) -> dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此轉換任務（可能已過期）。")

    serialized_results: dict[str, Any] = {}
    for t_name, res in job.results.items():
        artifacts_payload = []
        for a in res.artifacts:
            qs = _artifact_query(job_id, a.filename)
            artifacts_payload.append(
                {
                    "label": a.label,
                    "filename": a.filename,
                    "mime_type": a.mime_type,
                    "size_bytes": a.size_bytes,
                    "kind": a.kind,
                    "download_url": f"/api/download/{job_id}/{a.filename}{qs}",
                    "open_url": f"/api/open/{job_id}/{a.filename}{qs}",
                }
            )
        serialized_results[t_name] = {
            "target": res.target,
            "success": res.success,
            "sticker_count": res.sticker_count,
            "is_animated": res.is_animated,
            "warnings": res.warnings,
            "error": res.error,
            "stats": res.stats,
            "artifacts": artifacts_payload,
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


def _resolve_artifact_file(
    request: Request,
    job_id: str,
    filename: str,
    dl: str | None,
) -> tuple[Path, str, str]:
    safe_name = Path(filename).name
    if not _is_download_authorized(request, job_id, safe_name, dl):
        raise HTTPException(status_code=401, detail="請先輸入存取密碼解鎖。")
    job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="下載連結已過期。")
    target_path = job.work_dir / safe_name
    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="找不到檔案。")
    media_type = (
        "application/octet-stream"
        if safe_name.endswith(".wastickers")
        else "application/zip"
    )
    return target_path, safe_name, media_type


@app.get("/api/download/{job_id}/{filename}")
async def api_download(
    request: Request,
    job_id: str,
    filename: str,
    dl: str | None = Query(default=None),
) -> FileResponse:
    target_path, safe_name, media_type = _resolve_artifact_file(request, job_id, filename, dl)
    return FileResponse(
        path=target_path,
        filename=safe_name,
        media_type=media_type,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/api/open/{job_id}/{filename}")
async def api_open_artifact(
    request: Request,
    job_id: str,
    filename: str,
    dl: str | None = Query(default=None),
) -> FileResponse:
    """Serve .wastickers inline so iOS WebKit renders its native 'Open in Sticker Maker' view inside an in-app modal frame."""
    target_path, safe_name, media_type = _resolve_artifact_file(request, job_id, filename, dl)
    return FileResponse(
        path=target_path,
        filename=safe_name,
        media_type=media_type,
        content_disposition_type="inline",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


# Mount PWA static assets and root page
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
@app.get("/app")
@app.get("/app/")
async def index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
async def apple_touch_icon() -> FileResponse:
    return FileResponse(STATIC_DIR / "apple-touch-icon.png", media_type="image/png")
