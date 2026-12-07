from __future__ import annotations

import struct

from hdmi_transfer.core.protocols.fountain import (
    FOUNT_HEADER_CURRENT_PRE_CRC,
    FOUNT_MAGIC_V2,
)
from hdmi_transfer.domain.protocol_manifest import get_protocol_manifest


def test_protocol_manifest_exposes_profiles_and_headers() -> None:
    manifest = get_protocol_manifest()

    assert manifest.profiles["balanced"].width == 1920
    assert manifest.sequential.header_size == 17
    assert manifest.fountain.header_size == 16
    assert manifest.fountain.header_pre_crc == FOUNT_HEADER_CURRENT_PRE_CRC
    assert manifest.fountain.current_magic == FOUNT_MAGIC_V2


def test_manifest_exposes_segmented_spec() -> None:
    seg = get_protocol_manifest().segmented
    assert seg.magic == 0x5E67
    assert (seg.data_header_pre_crc, seg.data_header_size) == (29, 33)
    assert seg.header_frame_pre_crc == struct.calcsize(">HBQQIIIH")
    assert (seg.kind_data, seg.kind_header) == (1, 2)
    assert seg.default_segment_size == 32 * 1024 * 1024
    assert seg.max_chunks == 60000
    assert seg.header_interval_frames == 60
