"""API integration tests for Sticker Bridge FastAPI backend."""

from __future__ import annotations

import io
import time

from fastapi.testclient import TestClient
from PIL import Image

from sticker_bridge.web.app import app

client = TestClient(app)


def test_health_and_pwa_assets():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert any(s["name"] == "kakao" for s in body["sources"])
    assert {t["name"] for t in body["targets"]} == {"whatsapp", "telegram", "signal"}

    assert client.get("/").status_code == 200
    assert client.get("/manifest.json").status_code == 200
    assert client.get("/sw.js").status_code == 200


def test_proxy_blocks_unlisted_hosts():
    r = client.get("/api/proxy-image", params={"url": "https://example.com/secret.png"})
    assert r.status_code == 403


def test_local_upload_and_full_conversion_flow():
    # Create 3 small PNG images to test mobile upload -> WhatsApp + Telegram + Signal job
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

        # Start async conversion
        conv = tc.post(
            "/api/convert",
            json={
                "local_pack_id": pack["pack_id"],
                "targets": ["whatsapp", "telegram", "signal"],
                "title": "Mobile Test",
                "author": "Tester",
            },
        )
        assert conv.status_code == 200
        job_id = conv.json()["job_id"]

        # Poll until finished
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
        for target in ("whatsapp", "telegram", "signal"):
            assert status["results"][target]["success"] is True
            arts = status["results"][target]["artifacts"]
            assert len(arts) >= 1
            dl = tc.get(arts[0]["download_url"])
            assert dl.status_code == 200
            assert len(dl.content) > 100
