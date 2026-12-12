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

# RGB555 at 1080p and 1 px needs nine chunks. Shorten the 11-chunk
# code below by fixing its last two sources to zero. Minimum distances
# at 13/14/18/19 frames are 3/4/5/6. All seeds are outside 1..19.
SEG_SEEDS_9 = (128, 62, 101, 151, 36, 88, 174, 42, 27,
               4523, 55, 677, 105, 5962, 114, 5924, 289, 4566, 756)

# A full 32 MiB segment at 1080p, 1 px, 4 bpc has 11 chunks. These
# ordinary LT seeds encode the eleven unit vectors, the four Hamming
# parity equations and overall parity. No change to the frame format.
# Extra checks 17..20 use the cubic syndrome over GF(16), with the
# 16 Hamming positions labelled by their four check bits. Row 21 is
# their XOR. Minimum distances at 16/20/21 frames are 4/5/6. Seeds
# above 21 keep the mapping reversible for both transfers and trials.
SEG_SEEDS_11 = (207, 298, 322, 27, 101, 88, 174, 238, 119, 42, 36,
                63202, 37873, 13998, 53142, 727,
                6133, 1478, 7537, 4477, 1224)

# 44 source symbols at 2 px, 4 bpc. The first 44 LT rows are the
# identity. Parity rows were selected for distance >=3 at 53 and
# >=4 at 55 rows. The last three provide additional repair equations.
SEG_SEEDS_44 = (
    207, 859, 1132, 1406, 112, 168, 1074, 478, 1325, 279,
    519, 915, 2022, 322, 256, 237, 501, 552, 328, 703,
    600, 228, 1101, 313, 734, 604, 101, 229, 679, 343,
    231, 490, 448, 649, 2205, 390, 410, 538, 103, 174,
    503, 450, 283, 1225, 57693, 79256, 86799, 50545, 13754, 58363,
    33123, 34218, 76241, 47200, 80816, 31560, 86376, 89912,
)
# Inline data frames carry the v3 transfer fields plus segment index,
# seed, K, UTF-8 name, CRC32 and payload.
SEG_KIND_INLINE = 3
SEG_KIND_RS = 4
SEG_KIND_ZONED = 5
SEG_ZONE_COUNT = 16
SEG_RS_MAX_K = 64
SEG_INLINE_FMT = ">HBQQIIIHIIH"
SEG_INLINE_FIXED = struct.calcsize(SEG_INLINE_FMT) + 4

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
