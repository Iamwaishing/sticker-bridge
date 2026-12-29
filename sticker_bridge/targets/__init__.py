"""Target platform exporter registry."""

from sticker_bridge.targets.base import BaseTarget, ProgressCallback, TargetOptions
from sticker_bridge.targets.signal import SignalTarget
from sticker_bridge.targets.telegram import TelegramTarget
from sticker_bridge.targets.whatsapp import WhatsAppTarget

__all__ = [
    "BaseTarget",
    "ProgressCallback",
    "TargetOptions",
    "WhatsAppTarget",
    "TelegramTarget",
    "SignalTarget",
]
