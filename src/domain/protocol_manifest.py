"""Canonical manifest for protocol constants and built-in profiles."""

from __future__ import annotations

import json
import struct
from functools import lru_cache
from importlib.resources import files

from hdmi_transfer.domain.models import (
    FOUNTAIN_HEADER_SIZE,
    ProtocolManifest,
    ResolutionProfile,
    SegmentedSpec,
    SequentialSpec,
    FountainSpec,
    SEQUENTIAL_HEADER_SIZE,
)

# A full 32 MiB segment at 1080p, 1 px, 4 bpc has 11 chunks. These
# ordinary LT seeds encode the eleven unit vectors, the four Hamming
# parity equations and overall parity. No change to the frame format.
# Each value is >16 and unique so swapping with 1..16 is reversible.
SEG_SEEDS_11 = (207, 298, 322, 27, 101, 88, 174, 238, 119, 42, 36,
                63202, 37873, 13998, 53142, 727)

SEQ_HEADER_FMT = ">HBIIH"
SEQ_HEADER_PRE_CRC = struct.calcsize(SEQ_HEADER_FMT)
SEQ_CRC_SIZE = 4
FOUNTAIN_CRC_SIZE = 4
FOUNTAIN_HEADER_PRE_CRC = FOUNTAIN_HEADER_SIZE - FOUNTAIN_CRC_SIZE
FOUNTAIN_CURRENT_MAGIC_OFFSET = 1
# Segment wrap prefix: content_length u32 + SHA-256 digest (32 bytes).
SEG_WRAP_PREFIX_LEN = 4 + 32


@lru_cache(maxsize=1)
def get_protocol_manifest() -> ProtocolManifest:
    constants_path = files("hdmi_transfer.core").joinpath("constants.json")
    constants = json.loads(constants_path.read_text(encoding="utf-8"))

    profiles = {
        "speed": ResolutionProfile("speed", 1920, 1080, 8, 240),
        "balanced": ResolutionProfile("balanced", 1920, 1080, 8, 60),
        "hd6": ResolutionProfile("hd6", 1920, 1080, 6, 60),
        "hd4": ResolutionProfile("hd4", 1920, 1080, 4, 60),
        "hd2": ResolutionProfile("hd2", 1920, 1080, 2, 60),
        "hd1": ResolutionProfile("hd1", 1920, 1080, 1, 60),
        "quality": ResolutionProfile("quality", 3840, 2160, 8, 30),
    }

    return ProtocolManifest(
        width=constants["width"],
        height=constants["height"],
        block_size=constants["block_size"],
        threshold=constants["threshold"],
        profiles=profiles,
        sequential=SequentialSpec(
            magic=constants["seq_magic"],
            header_format=SEQ_HEADER_FMT,
            header_pre_crc=SEQ_HEADER_PRE_CRC,
            crc_size=SEQ_CRC_SIZE,
            header_size=SEQUENTIAL_HEADER_SIZE,
        ),
        fountain=FountainSpec(
            magic=constants["fountain_magic"],
            current_magic=(
                constants["fountain_magic"] + FOUNTAIN_CURRENT_MAGIC_OFFSET
            ) & 0xFFFF,
            header_pre_crc=FOUNTAIN_HEADER_PRE_CRC,
            header_size=FOUNTAIN_HEADER_SIZE,
        ),
        segmented=SegmentedSpec(magic=constants["segmented_magic"]),
    )
