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
        assert body["version"] == "0.3.1"
        assert body["auth_required"] is False
        assert body["telegram_enabled"] is False
        assert body["signal_enabled"] is False
        assert any(s["name"] == "kakao" for s in body["sources"])
        assert {t["name"] for t in body["targets"]} == {"whatsapp"}

        assert tc.get("/").status_code == 200
        assert tc.get("/app/").status_code == 200
        manifest_resp = tc.get("/manifest.json")
        assert manifest_resp.status_code == 200
        assert manifest_resp.json()["scope"] == "/app/"
        assert tc.get("/sw.js").status_code == 200
        icon_resp = tc.get("/apple-touch-icon.png")
        assert icon_resp.status_code == 200
        assert icon_resp.content.startswith(b"\x89PNG")

        # Update check detects outdated client version cleanly
        upd = tc.get("/api/check-update", params={"client_version": "0.1.0"})
        assert upd.status_code == 200
        assert upd.json()["client_outdated"] is True
        assert upd.json()["current_version"] == "0.3.1"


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
        assert "attachment" in dl.headers.get("content-disposition", "").lower()

        inline_resp = tc.get(arts[0]["open_url"])
        assert inline_resp.status_code == 200
        assert inline_resp.content == dl.content
        assert "inline" in inline_resp.headers.get("content-disposition", "").lower()


def test_signed_download_token_when_password_enabled(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "pin-token-test-2026")
    files = []
    for i in range(3):
        buf = io.BytesIO()
        im = Image.new("RGBA", (180, 180), (40 * i, 150, 90, 255))
        im.save(buf, format="PNG")
        files.append(("files", (f"t_{i}.png", buf.getvalue(), "image/png")))

    with TestClient(app) as tc:
        assert tc.post("/api/auth/login", json={"password": "pin-token-test-2026"}).status_code == 200
        up = tc.post("/api/upload-local", files=files, data={"title": "Signed Test", "author": "Tester"})
        assert up.status_code == 200
        conv = tc.post(
            "/api/convert",
            json={"local_pack_id": up.json()["pack_id"], "targets": ["whatsapp"]},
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
        assert status and status["status"] == "completed"
        art = status["results"]["whatsapp"]["artifacts"][0]
        assert "?dl=" in art["download_url"]
        assert "?dl=" in art["open_url"]

        # Log out (simulating isolated Safari / SFSafariViewController cookie jar)
        assert tc.post("/api/auth/logout").status_code == 200

        # Without ?dl= token, download & open are rejected with 401
        bare_download = art["download_url"].split("?", 1)[0]
        bare_open = art["open_url"].split("?", 1)[0]
        assert tc.get(bare_download).status_code == 401
        assert tc.get(bare_open).status_code == 401
        assert tc.get(f"{bare_download}?dl=9999999999.deadbeef").status_code == 401

        # With valid signed ?dl= token, both succeed even without session cookie
        assert tc.get(art["download_url"]).status_code == 200
        ok_inline = tc.get(art["open_url"])
        assert ok_inline.status_code == 200
        assert "inline" in ok_inline.headers.get("content-disposition", "").lower()


def test_batch_convert_multiple_urls_and_zip_bundle(monkeypatch, tmp_path):
    import zipfile
    from sticker_bridge.sources.local import LocalSource
    import sticker_bridge.web.app as web_app

    monkeypatch.delenv("APP_PASSWORD", raising=False)

    pack_dirs = {}
    for slug, title, color in [
        ("pack-alpha", "Alpha Pack", (220, 80, 90, 255)),
        ("pack-beta", "Beta Pack", (60, 170, 120, 255)),
    ]:
        pdir = tmp_path / slug
        pdir.mkdir()
        paths = []
        for i in range(3):
            p = pdir / f"{i + 1:02d}.png"
            Image.new("RGBA", (180, 180), color).save(p, format="PNG")
            paths.append(p)
        pack_dirs[f"https://e.kakao.com/t/{slug}"] = LocalSource.build_pack_from_paths(
            paths, title=title, author="BatchTester", pack_id=slug
        )

    async def fake_fetch(url: str, source_hint: str | None = None):
        if url in pack_dirs:
            return pack_dirs[url]
        raise ValueError("找不到該貼圖包")

    monkeypatch.setattr(web_app, "fetch_sticker_pack", fake_fetch)

    with TestClient(app) as tc:
        resp = tc.post(
            "/api/convert-batch",
            json={
                "urls": [
                    "https://e.kakao.com/t/pack-alpha",
                    "https://e.kakao.com/t/pack-beta",
                    "https://e.kakao.com/t/pack-alpha",  # duplicate should be ignored
                    "https://e.kakao.com/t/non-existent",  # should produce warning, not fail batch
                ],
                "force_static": True,
            },
        )
        assert resp.status_code == 200
        job_id = resp.json()["job_id"]

        status = None
        for _ in range(80):
            jr = tc.get(f"/api/jobs/{job_id}")
            assert jr.status_code == 200
            status = jr.json()
            if status["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)

        assert status is not None
        assert status["status"] == "completed", status.get("error")
        wa = status["results"]["whatsapp"]
        assert wa["success"] is True
        assert wa["stats"]["batch"] is True
        assert wa["stats"]["pack_count"] == 2
        assert wa["stats"]["failed_count"] == 1
        assert wa["sticker_count"] == 6
        assert len(wa["warnings"]) == 1

        arts = wa["artifacts"]
        assert arts[0]["kind"] == "batch_zip"
        assert arts[0]["filename"] == "sticker-bridge-batch-2packs.zip"
        individual = [a for a in arts if a["kind"] == "wastickers"]
        assert len(individual) == 2

        zip_resp = tc.get(arts[0]["download_url"])
        assert zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            names = zf.namelist()
            assert len(names) == 2
            assert all(n.endswith(".wastickers") for n in names)
            # Verify each .wastickers inside the batch ZIP is itself valid
            for inner_name in names:
                with zipfile.ZipFile(io.BytesIO(zf.read(inner_name))) as inner_zf:
                    inner_files = set(inner_zf.namelist())
                    assert {"title.txt", "author.txt", "cover.png", "01.webp"}.issubset(inner_files)

        # Individual .wastickers links also work
        for ind in individual:
            r_ind = tc.get(ind["download_url"])
            assert r_ind.status_code == 200
            assert len(r_ind.content) > 100
