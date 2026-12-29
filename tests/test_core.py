"""Unit tests for Sticker Bridge core encoders, Signal crypto/protobuf, and Kakao parsing."""

from __future__ import annotations

from pathlib import Path
from secrets import token_hex

from PIL import Image

from sticker_bridge.media.converter import (
    SIGNAL_MAX_BYTES,
    TELEGRAM_VIDEO_MAX_BYTES,
    WHATSAPP_ANIM_MAX_BYTES,
    encode_signal_sticker,
    encode_telegram_sticker,
    encode_whatsapp_sticker,
    encode_whatsapp_tray,
)
from sticker_bridge.sources.kakao import KakaoSource
from sticker_bridge.targets.signal import (
    decrypt_signal_blob,
    derive_signal_keys,
    encode_signal_manifest,
    encrypt_signal_blob,
)
from sticker_bridge.targets.telegram import _build_tg_short_name


def _make_animated_webp(path: Path, frames: int = 12, size: int = 360) -> Path:
    imgs = []
    for i in range(frames):
        im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        # Draw shifting colored square
        box_color = (220, (i * 20) % 255, 80, 255)
        for x in range(60 + i * 8, 180 + i * 8):
            for y in range(60, 180):
                im.putpixel((x, y), box_color)
        imgs.append(im)
    imgs[0].save(
        path,
        format="WEBP",
        save_all=True,
        append_images=imgs[1:],
        duration=100,
        loop=0,
    )
    return path


def test_kakao_can_handle():
    src = KakaoSource()
    assert src.can_handle("https://e.kakao.com/t/mangomee-meme-collection?t_obj=search")
    assert src.can_handle("https://emoticon.kakao.com/items/abc")
    assert src.can_handle("kakao:mangomee-meme-collection")
    assert not src.can_handle("https://store.line.me/stickershop/product/123")


def test_telegram_short_name_rules():
    name = _build_tg_short_name("123-mangomee-meme-collection!!!", "my_sticker_bot")
    assert name.endswith("_by_my_sticker_bot")
    assert name[0].isalpha()
    assert len(name) <= 64


def test_signal_crypto_and_manifest_roundtrip():
    pack_key = token_hex(32)
    aes_key, hmac_key = derive_signal_keys(pack_key)
    manifest = encode_signal_manifest(
        title="Mangomee Test",
        author="Yurang",
        stickers=[(0, "😊", "image/png"), (1, "🔥", "image/png")],
        cover_id=0,
        cover_content_type="image/png",
    )
    assert b"Mangomee Test" in manifest
    assert b"image/png" in manifest

    blob = encrypt_signal_blob(manifest, aes_key, hmac_key)
    recovered = decrypt_signal_blob(blob, pack_key)
    assert recovered == manifest


def test_all_three_animated_encoders_within_limits(tmp_path: Path):
    src = _make_animated_webp(tmp_path / "sample.webp")

    wa = encode_whatsapp_sticker(src, tmp_path / "wa.webp")
    assert wa.is_animated
    assert (wa.width, wa.height) == (512, 512)
    assert wa.size_bytes <= WHATSAPP_ANIM_MAX_BYTES

    tray = encode_whatsapp_tray(src, tmp_path / "tray.png")
    assert (tray.width, tray.height) == (96, 96)
    assert tray.size_bytes <= 50_000

    tg = encode_telegram_sticker(src, tmp_path, "tg")
    assert tg.is_animated
    assert tg.path.suffix == ".webm"
    assert max(tg.width, tg.height) == 512
    assert tg.size_bytes <= TELEGRAM_VIDEO_MAX_BYTES

    sig = encode_signal_sticker(src, tmp_path, "sig")
    assert sig.is_animated
    assert sig.path.suffix == ".png"
    assert (sig.width, sig.height) == (512, 512)
    assert sig.size_bytes <= SIGNAL_MAX_BYTES
