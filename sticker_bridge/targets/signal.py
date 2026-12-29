"""Signal target exporter (512x512 APNG/WebP ZIP + encrypted Signal CDN auto-upload)."""

from __future__ import annotations

import asyncio
import os
import re
import zipfile
from binascii import unhexlify
from pathlib import Path
from secrets import token_bytes, token_hex

import httpx
from cryptography.hazmat.primitives import hashes, hmac, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from sticker_bridge.media.converter import (
    SIGNAL_MAX_BYTES,
    EncodedSticker,
    encode_signal_sticker,
)
from sticker_bridge.models import (
    ExportArtifact,
    ExportLink,
    StickerItem,
    StickerPack,
    TargetExportResult,
)
from sticker_bridge.targets.base import BaseTarget, ProgressCallback, TargetOptions

SIGNAL_SERVICE_FORM_URL = "https://chat.signal.org/v1/sticker/pack/form/{nb_stickers}"
SIGNAL_CDN_URL = "https://cdn.signal.org/"
SIGNAL_MAX_STICKERS = 200


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return cleaned[:48] or "stickers"


# ---------------------------------------------------------------------------
# Pure-Python Protobuf Wire Encoder for Signal Stickers.proto
# (Zero protobuf version conflicts!)
#
# message Pack {
#   message Sticker {
#     optional uint32 id          = 1;
#     optional string emoji       = 2;
#     optional string contentType = 3;
#   }
#   optional string  title    = 1;
#   optional string  author   = 2;
#   optional Sticker cover    = 3;
#   repeated Sticker stickers = 4;
# }
# ---------------------------------------------------------------------------

def _encode_varint(value: int) -> bytes:
    out = bytearray()
    v = int(value)
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v & 0x7F)
    return bytes(out)


def _pb_varint(field_num: int, value: int) -> bytes:
    tag = (field_num << 3) | 0
    return _encode_varint(tag) + _encode_varint(value)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    tag = (field_num << 3) | 2
    return _encode_varint(tag) + _encode_varint(len(payload)) + payload


def _pb_string(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


def encode_signal_sticker_pb(sticker_id: int, emoji: str, content_type: str | None = None) -> bytes:
    buf = bytearray()
    buf += _pb_varint(1, sticker_id)
    if emoji:
        buf += _pb_string(2, emoji)
    if content_type:
        buf += _pb_string(3, content_type)
    return bytes(buf)


def encode_signal_manifest(
    title: str,
    author: str,
    stickers: list[tuple[int, str, str]],
    cover_id: int = 0,
    cover_content_type: str | None = None,
) -> bytes:
    buf = bytearray()
    buf += _pb_string(1, title)
    buf += _pb_string(2, author)
    buf += _pb_bytes(3, encode_signal_sticker_pb(cover_id, "", cover_content_type))
    for sid, emoji, ctype in stickers:
        buf += _pb_bytes(4, encode_signal_sticker_pb(sid, emoji, ctype))
    return bytes(buf)


# ---------------------------------------------------------------------------
# Signal Pack Encryption (HKDF-SHA256 + AES-256-CBC + HMAC-SHA256)
# ---------------------------------------------------------------------------

def derive_signal_keys(pack_key_hex: str) -> tuple[bytes, bytes]:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=512,
        salt=None,
        info=b"Sticker Pack",
    )
    derived = hkdf.derive(unhexlify(pack_key_hex))
    return derived[:32], derived[32:64]


def encrypt_signal_blob(plaintext: bytes, aes_key: bytes, hmac_key: bytes, iv: bytes | None = None) -> bytes:
    iv_bytes = iv if iv is not None else token_bytes(16)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()

    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv_bytes))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()

    mac = hmac.HMAC(hmac_key, hashes.SHA256())
    mac.update(iv_bytes + ciphertext)
    return iv_bytes + ciphertext + mac.finalize()


def decrypt_signal_blob(blob: bytes, pack_key_hex: str) -> bytes:
    aes_key, hmac_key = derive_signal_keys(pack_key_hex)
    iv_bytes = blob[:16]
    ciphertext = blob[16:-32]
    tag = blob[-32:]

    mac = hmac.HMAC(hmac_key, hashes.SHA256())
    mac.update(blob[:-32])
    mac.verify(tag)

    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv_bytes))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()

    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


class SignalTarget(BaseTarget):
    name = "signal"
    display_name = "Signal"
    description = "512×512 APNG 動態貼圖（自動壓縮 ≤ 300 KiB）+ 支援加密自動上傳生成 signal.art 連結"

    async def export(
        self,
        pack: StickerPack,
        downloaded_items: list[tuple[StickerItem, Path]],
        output_dir: Path,
        options: TargetOptions,
        on_progress: ProgressCallback | None = None,
    ) -> TargetExportResult:
        sig_dir = output_dir / "signal"
        sig_dir.mkdir(parents=True, exist_ok=True)
        title = (options.title or pack.title or "Sticker Pack").strip()[:64]
        author = (options.author or pack.author or "Sticker Bridge").strip()[:64]
        safe_slug = _safe_filename(pack.pack_id)

        warnings: list[str] = []
        items_to_process = downloaded_items[:SIGNAL_MAX_STICKERS]
        if len(downloaded_items) > SIGNAL_MAX_STICKERS:
            warnings.append(f"Signal 每個貼圖包最多 {SIGNAL_MAX_STICKERS} 張，已自動截取前 {SIGNAL_MAX_STICKERS} 張。")

        total = len(items_to_process)
        max_workers = int(os.getenv("MAX_WORKERS") or min(4, os.cpu_count() or 2))
        sem = asyncio.Semaphore(max(1, max_workers))
        completed = 0

        async def _encode_one(idx: int, item: StickerItem, src_path: Path) -> tuple[int, StickerItem, EncodedSticker]:
            nonlocal completed
            async with sem:
                res = await asyncio.to_thread(
                    encode_signal_sticker,
                    src_path,
                    sig_dir,
                    f"{idx:02d}",
                    options.force_static,
                )
                completed += 1
                if on_progress:
                    on_progress(self.name, completed, total, f"Signal APNG 轉檔與壓縮中 ({completed}/{total})")
                return idx, item, res

        triples = await asyncio.gather(
            *(_encode_one(idx, item, src_path) for idx, (item, src_path) in enumerate(items_to_process, start=1))
        )
        triples.sort(key=lambda t: t[0])
        encoded: list[tuple[StickerItem, EncodedSticker]] = []
        for idx, item, res in triples:
            if res.size_bytes > 307_200:
                warnings.append(
                    f"第 {idx} 張貼圖大小為 {res.size_bytes // 1024} KiB，略高於 Signal 300 KiB 上限。"
                )
            encoded.append((item, res))

        if not encoded:
            return TargetExportResult(target=self.name, success=False, error="沒有可轉換的貼圖。")

        any_anim = any(e.is_animated for _, e in encoded)

        # Package ZIP
        zip_name = f"{safe_slug}_signal.zip"
        zip_path = output_dir / zip_name
        readme_text = (
            f"Signal Sticker Pack: {title}\n"
            f"Author: {author}\n"
            f"Stickers: {len(encoded)}\n\n"
            "手動匯入方法（Signal Desktop）：\n"
            "1. 開啟 Signal Desktop -> 檔案 (File) -> 建立／上傳貼圖包\n"
            "2. 將解壓後的所有圖片拖入即可發布並取得安裝連結。\n"
        )
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README_IMPORT.txt", readme_text.encode("utf-8"))
            for _, enc in encoded:
                zf.write(enc.path, arcname=enc.path.name)

        artifacts = [
            ExportArtifact(
                label="下載 Signal 貼圖壓縮包 (.zip)",
                filename=zip_name,
                path=zip_path,
                mime_type="application/zip",
                size_bytes=zip_path.stat().st_size,
                kind="zip",
            )
        ]
        links: list[ExportLink] = []

        # Optional encrypted upload to Signal CDN
        sig_uuid = (options.signal_uuid or os.getenv("SIGNAL_UUID") or "").strip()
        sig_pass = (options.signal_password or os.getenv("SIGNAL_PASSWORD") or "").strip()

        if options.signal_upload:
            if not sig_uuid or not sig_pass:
                warnings.append(
                    "已勾選 Signal 自動上傳，但未填寫 Signal UUID 或 Password，僅產生離線 ZIP 檔案。"
                )
            else:
                try:
                    if on_progress:
                        on_progress(self.name, total, total, "正在加密並上傳至 Signal 伺服器...")
                    pack_id, pack_key = await self._upload_to_signal_cdn(
                        signal_uuid=sig_uuid,
                        signal_password=sig_pass,
                        title=title,
                        author=author,
                        encoded_items=encoded,
                        default_emoji=options.default_emoji or "😊",
                    )
                    links.append(
                        ExportLink(
                            label="喺 Signal 直接加入貼圖包",
                            url=f"https://signal.art/addstickers/#pack_id={pack_id}&pack_key={pack_key}",
                            deep_link=f"sgnl://addstickers/?pack_id={pack_id}&pack_key={pack_key}",
                        )
                    )
                except Exception as exc:
                    warnings.append(f"Signal 自動上傳失敗（仍可下載 ZIP 透過桌面版匯入）：{exc}")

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
                "format": "APNG 512×512" if any_anim else "Static WebP 512×512",
            },
        )

    async def _upload_to_signal_cdn(
        self,
        signal_uuid: str,
        signal_password: str,
        title: str,
        author: str,
        encoded_items: list[tuple[StickerItem, EncodedSticker]],
        default_emoji: str,
    ) -> tuple[str, str]:
        """Encrypt manifest & stickers and upload directly to Signal's CDN."""
        nb_stickers = len(encoded_items)
        pack_key = token_hex(32)
        aes_key, hmac_key = derive_signal_keys(pack_key)

        manifest_entries: list[tuple[int, str, str]] = []
        sticker_payloads: list[tuple[int, bytes]] = []
        for sid, (item, enc) in enumerate(encoded_items):
            manifest_entries.append((sid, item.emoji or default_emoji, enc.mime_type))
            sticker_payloads.append((sid, enc.path.read_bytes()))

        cover_ctype = encoded_items[0][1].mime_type
        manifest_bytes = encode_signal_manifest(
            title=title,
            author=author,
            stickers=manifest_entries,
            cover_id=0,
            cover_content_type=cover_ctype,
        )

        async with httpx.AsyncClient(timeout=120.0) as client:
            reg_resp = await client.get(
                SIGNAL_SERVICE_FORM_URL.format(nb_stickers=nb_stickers),
                auth=(signal_uuid, signal_password),
            )
            if reg_resp.status_code == 401:
                raise RuntimeError("Signal UUID 或 Password 驗證失敗 (HTTP 401)")
            if reg_resp.status_code == 413:
                raise RuntimeError("觸發 Signal 上傳速率限制 (HTTP 413)，請稍後再試")
            if not (200 <= reg_resp.status_code < 300):
                raise RuntimeError(f"Signal 註冊貼圖包失敗 (HTTP {reg_resp.status_code})")

            pack_attrs = reg_resp.json()
            pack_id = pack_attrs["packId"]

            # Upload encrypted manifest
            enc_manifest = encrypt_signal_blob(manifest_bytes, aes_key, hmac_key)
            await _upload_cdn_object(client, pack_attrs["manifest"], enc_manifest)

            # Upload encrypted stickers with bounded concurrency (5 at a time)
            sem = asyncio.Semaphore(5)

            async def _upload_one(sid: int, raw: bytes) -> None:
                async with sem:
                    enc_blob = encrypt_signal_blob(raw, aes_key, hmac_key)
                    await _upload_cdn_object(client, pack_attrs["stickers"][sid], enc_blob)

            await asyncio.gather(*(_upload_one(sid, raw) for sid, raw in sticker_payloads))
            return pack_id, pack_key


async def _upload_cdn_object(client: httpx.AsyncClient, creds: dict, encrypted_data: bytes) -> None:
    files = {
        "key": (None, creds["key"]),
        "x-amz-credential": (None, creds["credential"]),
        "acl": (None, creds["acl"]),
        "x-amz-algorithm": (None, creds["algorithm"]),
        "x-amz-date": (None, creds["date"]),
        "policy": (None, creds["policy"]),
        "x-amz-signature": (None, creds["signature"]),
        "Content-Type": (None, "application/octet-stream"),
        "file": (None, encrypted_data, "application/octet-stream"),
    }
    resp = await client.post(SIGNAL_CDN_URL, files=files)
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(f"Signal CDN 上傳失敗 (HTTP {resp.status_code})")
