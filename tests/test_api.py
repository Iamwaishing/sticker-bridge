"""API integration tests for Sticker Bridge FastAPI backend."""

from __future__ import annotations

import io
import time

from fastapi.testclient import TestClient
from PIL import Image

from sticker_bridge.web.app import app


def test_health_and_pwa_assets(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.delenv("ENABLE_SIGNAL", raising=False)
    with TestClient(app) as tc:
        r = tc.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["version"] == "0.2.0"
        assert body["auth_required"] is False
        assert body["telegram_enabled"] is False
        assert body["signal_enabled"] is False
        assert any(s["name"] == "kakao" for s in body["sources"])
        assert {t["name"] for t in body["targets"]} == {"whatsapp"}

        assert tc.get("/").status_code == 200
        assert tc.get("/manifest.json").status_code == 200
        assert tc.get("/sw.js").status_code == 200
        icon_resp = tc.get("/apple-touch-icon.png")
        assert icon_resp.status_code == 200
        assert icon_resp.content.startswith(b"\x89PNG")

        # Update check detects outdated client version cleanly
        upd = tc.get("/api/check-update", params={"client_version": "0.1.0"})
        assert upd.status_code == 200
        assert upd.json()["client_outdated"] is True
        assert upd.json()["current_version"] == "0.2.0"


def test_app_password_lock_flow(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "super-secret-pin-2026")
    with TestClient(app) as tc:
        # Unauthenticated requests should be blocked with 401
        health = tc.get("/api/health").json()
        assert health["auth_required"] is True
        assert health["authenticated"] is False

        assert tc.post("/api/fetch", json={"url": "https://e.kakao.com/t/x"}).status_code == 401
        assert tc.get("/api/proxy-image", params={"url": "https://item.kakaocdn.net/x"}).status_code == 401

        # Wrong password rejected
        bad = tc.post("/api/auth/login", json={"password": "wrong"})
        assert bad.status_code == 401

        # Correct password sets session cookie & unlocks
        ok = tc.post("/api/auth/login", json={"password": "super-secret-pin-2026"})
        assert ok.status_code == 200
        assert ok.json()["authenticated"] is True

        status_after = tc.get("/api/auth/status").json()
        assert status_after["authenticated"] is True

        # SSRF proxy guard still returns 403 (proving auth passed!)
        assert tc.get("/api/proxy-image", params={"url": "https://example.com/x"}).status_code == 403

        # Logout clears session & re-locks
        assert tc.post("/api/auth/logout").status_code == 200
        assert tc.post("/api/fetch", json={"url": "https://e.kakao.com/t/x"}).status_code == 401


def test_proxy_blocks_unlisted_hosts(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    with TestClient(app) as tc:
        r = tc.get("/api/proxy-image", params={"url": "https://example.com/secret.png"})
        assert r.status_code == 403


def test_local_upload_and_whatsapp_conversion_flow(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.delenv("ENABLE_TELEGRAM", raising=False)
    monkeypatch.delenv("ENABLE_SIGNAL", raising=False)
    files = []
    for i in range(3):
        buf = io.BytesIO()
        im = Image.new("RGBA", (200, 200), (20 * i, 120, 200, 255))
        im.save(buf, format="PNG")
        files.append(("files", (f"s_{i}.png", buf.getvalue(), "image/png")))

    with TestClient(app) as tc:
        up = tc.post("/api/upload-local", files=files, data={"title": "Mobile Test", "author": "Tester"})
        assert up.status_code == 200
        pack = up.json()
        assert pack["count"] == 3

        # Disabled targets are rejected cleanly
        for disabled in ("telegram", "signal"):
            resp = tc.post(
                "/api/convert",
                json={"local_pack_id": pack["pack_id"], "targets": [disabled]},
            )
            assert resp.status_code == 400

        # WhatsApp conversion succeeds
        conv = tc.post(
            "/api/convert",
            json={
                "local_pack_id": pack["pack_id"],
                "targets": ["whatsapp"],
                "title": "Mobile Test",
                "author": "Tester",
            },
        )
        assert conv.status_code == 200
        job_id = conv.json()["job_id"]

        status = None
        for _ in range(50):
            jr = tc.get(f"/api/jobs/{job_id}")
            assert jr.status_code == 200
            status = jr.json()
            if status["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)

        assert status is not None
        assert status["status"] == "completed", status.get("error")
        assert set(status["results"].keys()) == {"whatsapp"}
        wa = status["results"]["whatsapp"]
        assert wa["success"] is True
        arts = wa["artifacts"]
        assert len(arts) == 2
        assert arts[0]["filename"].endswith(".wastickers")
        dl = tc.get(arts[0]["download_url"])
        assert dl.status_code == 200
        assert len(dl.content) > 100
