"""Command-line interface for Sticker Bridge (`sticker-bridge`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import uvicorn

from sticker_bridge.registry import (
    convert_sticker_pack,
    fetch_sticker_pack,
    list_sources,
    list_targets,
)
from sticker_bridge.targets.base import TargetOptions


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sticker-bridge",
        description="將 Kakao 等平台貼圖轉換並上架到 WhatsApp / Telegram / Signal",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # serve
    p_serve = sub.add_parser("serve", help="啟動手機版 PWA 網頁伺服器")
    p_serve.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"), help="綁定 IP（預設 0.0.0.0 方便手機同 Wi-Fi 連線）")
    p_serve.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")), help="埠號（預設 8000）")
    p_serve.add_argument("--reload", action="store_true", help="開發模式自動重載")

    # info
    p_info = sub.add_parser("info", help="抓取並顯示貼圖包資訊")
    p_info.add_argument("url", help="貼圖網址（例如 https://e.kakao.com/t/mangomee-meme-collection）或本地資料夾路徑")
    p_info.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式輸出")

    # convert
    p_conv = sub.add_parser("convert", help="轉換貼圖到指定平台並輸出檔案／自動上架")
    p_conv.add_argument("url", help="貼圖網址或本地資料夾路徑")
    p_conv.add_argument(
        "--to",
        nargs="+",
        default=["whatsapp", "telegram"],
        choices=["whatsapp", "telegram", "signal"],
        help="目標平台（可多選，預設 whatsapp telegram）",
    )
    p_conv.add_argument("-o", "--output", default="output", help="輸出資料夾（預設 ./output）")
    p_conv.add_argument("--title", help="自訂貼圖包名稱")
    p_conv.add_argument("--author", help="自訂作者名稱")
    p_conv.add_argument("--static", action="store_true", help="強制只輸出靜態貼圖")
    p_conv.add_argument("--emoji", default="😊", help="Telegram／Signal 預設對應 Emoji")
    p_conv.add_argument(
        "--select",
        help="只轉換指定編號（1-based，例如 1,2,5-10）",
    )
    # Telegram Bot upload
    p_conv.add_argument("--tg-upload", action="store_true", help="透過 Telegram Bot API 一鍵上架")
    p_conv.add_argument("--tg-token", help="Telegram Bot Token（或設 TELEGRAM_BOT_TOKEN）")
    p_conv.add_argument("--tg-user-id", help="Telegram 數字 User ID（或設 TELEGRAM_USER_ID）")
    p_conv.add_argument("--tg-name", help="Telegram 貼圖包短網址前綴")
    # Signal upload
    p_conv.add_argument("--signal-upload", action="store_true", help="加密並自動上傳至 Signal")
    p_conv.add_argument("--signal-uuid", help="Signal UUID（或設 SIGNAL_UUID）")
    p_conv.add_argument("--signal-password", help="Signal Password（或設 SIGNAL_PASSWORD）")

    # platforms
    sub.add_parser("platforms", help="列出目前支援的來源與目標平台")
    return parser


def _parse_selection(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    indices: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            indices.update(range(int(a), int(b) + 1))
        else:
            indices.add(int(part))
    return sorted(indices)


async def _cmd_info(args: argparse.Namespace) -> int:
    pack = await fetch_sticker_pack(args.url)
    if args.as_json:
        print(json.dumps(pack.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print(f"來源：{pack.source}")
    print(f"標題：{pack.title}")
    print(f"作者：{pack.author}")
    print(f"類型：{'動態貼圖' if pack.is_animated else '靜態貼圖'}")
    print(f"張數：{len(pack.stickers)}")
    print(f"連結：{pack.source_url}")
    return 0


async def _cmd_convert(args: argparse.Namespace) -> int:
    print(f"🔍 正在讀取貼圖資訊：{args.url}")
    pack = await fetch_sticker_pack(args.url)
    print(f"✓ 找到「{pack.title}」（{pack.author}），共 {len(pack.stickers)} 張{'動態' if pack.is_animated else '靜態'}貼圖")

    out_dir = Path(args.output).expanduser().resolve() / pack.pack_id
    out_dir.mkdir(parents=True, exist_ok=True)

    options = TargetOptions(
        title=args.title,
        author=args.author,
        force_static=args.static,
        default_emoji=args.emoji,
        telegram_upload=args.tg_upload,
        telegram_bot_token=args.tg_token,
        telegram_user_id=args.tg_user_id,
        telegram_short_name=args.tg_name,
        signal_upload=args.signal_upload,
        signal_uuid=args.signal_uuid,
        signal_password=args.signal_password,
    )

    def _on_progress(stage: str, cur: int, total: int, msg: str) -> None:
        print(f"  [{stage}] {msg}", flush=True)

    results = await convert_sticker_pack(
        pack=pack,
        target_names=args.to,
        output_dir=out_dir,
        options=options,
        selected_indices=_parse_selection(args.select),
        on_progress=_on_progress,
    )

    print("\n================ 轉換結果 ================")
    any_failed = False
    for name, res in results.items():
        if not res.success:
            any_failed = True
            print(f"✗ {name}: {res.error}")
            continue
        stats_str = ", ".join(f"{k}={v}" for k, v in res.stats.items())
        print(f"✓ {name} ({res.sticker_count} 張) — {stats_str}")
        for art in res.artifacts:
            print(f"    📦 {art.label}: {art.path} ({art.size_bytes / 1024:.1f} KB)")
        for ln in res.links:
            print(f"    🔗 {ln.label}: {ln.url}")
            if ln.deep_link:
                print(f"       📱 App 連結: {ln.deep_link}")
        for w in res.warnings:
            print(f"    ⚠️  {w}")
    return 1 if any_failed else 0


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        print(f"🚀 Sticker Bridge 啟動於 http://{args.host}:{args.port}")
        print("📱 手機連接同一個 Wi-Fi 後，打開電腦區域網 IP 即可直接在手機操作！")
        uvicorn.run(
            "sticker_bridge.web.app:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
        )
        return

    if args.command == "platforms":
        print("支援來源平台 (Sources):")
        for s in list_sources():
            print(f"  - {s['name']}: {s['display_name']} — {s['description']}")
        print("\n支援目標平台 (Targets):")
        for t in list_targets():
            print(f"  - {t['name']}: {t['display_name']} — {t['description']}")
        return

    if args.command == "info":
        sys.exit(asyncio.run(_cmd_info(args)))

    if args.command == "convert":
        sys.exit(asyncio.run(_cmd_convert(args)))


if __name__ == "__main__":
    main()
