"""CLI interface layer for HDMI Transfer."""

from hdmi_transfer.domain.transfer_defaults import (
    DEFAULT_BITS_PER_CHANNEL,
    SUPPORTED_BITS_PER_CHANNEL,
)

__all__ = [
    "calibrate",
    "receive",
    "receiver_console",
    "saved_bpc",
    "send",
    "sender_console",
]


def saved_bpc(cfg: dict) -> int:
    """Use a supported encoding even when a console opens an older settings file."""
    value = cfg.get("bpc")
    if isinstance(value, str) and value in {str(n) for n in SUPPORTED_BITS_PER_CHANNEL}:
        return int(value)
    return value if type(value) is int and value in SUPPORTED_BITS_PER_CHANNEL else DEFAULT_BITS_PER_CHANNEL
