"""Segmented v3 frame codec, segment wrap and stream encoder."""

import os
from dataclasses import replace

import numpy as np
import pytest

from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.protocols import get_protocol
from hdmi_transfer.core.protocols.fountain import FountainDecoder, FountainProtocol
from hdmi_transfer.core.protocols.segmented import (
    DataFrameHeader,
    SegmentedProtocol,
    SegmentedStreamEncoder,
    TransferHeader,
    build_droplet,
    compute_transfer_id,
    encode_data_frame_bytes,
    encode_header_frame_bytes,
    parse_frame_bytes,
    plan_segment_size,
    segment_count,
    segment_k,
    unwrap_segment,
    verified_segment_view,
    wrap_segment,
)


def test_verified_content_reuses_the_owned_segment_buffer():
    wrapped = bytearray(wrap_segment(b"abc") + b"padding")
    view = verified_segment_view(wrapped)
    assert view == b"abc" and view.obj is wrapped and view.readonly
    wrapped[36] ^= 1
    assert verified_segment_view(wrapped) is None


def test_systematic_droplet_keeps_only_immutable_sources():
    source = b"abc"
    decoder = FountainDecoder(1, len(source))
    decoder.add_droplet(1, source)
    assert decoder.chunks[0].base is source
    mutable = bytearray(source)
    decoder = FountainDecoder(1, len(source))
    decoder.add_droplet(1, mutable)
    mutable[0] = 0
    assert decoder.get_file_data() == source


def test_data_frame_roundtrip_and_crc():
    h = DataFrameHeader(transfer_id=0x0123456789ABCDEF, segment_index=7, segment_count=288,
                        segment_size=33554432, seed=42, k=1382)
    raw = encode_data_frame_bytes(h, b"\x05" * 100, frame_size=133)
    assert len(raw) == 133
    frame = parse_frame_bytes(raw, payload_size=100)
    assert frame.kind == "data" and frame.data == h and frame.payload == b"\x05" * 100
    corrupted = raw[:40] + bytes([raw[40] ^ 1]) + raw[41:]
    assert parse_frame_bytes(corrupted, payload_size=100) is None


def test_parse_rejects_bad_magic_kind_and_lengths():
    h = DataFrameHeader(1, 0, 1, 10, 1, 1)
    raw = encode_data_frame_bytes(h, b"\x01" * 10, frame_size=43)
    assert parse_frame_bytes(b"\x00\x00" + raw[2:], 10) is None
    assert parse_frame_bytes(raw[:2] + b"\x09" + raw[3:], 10) is None
    assert parse_frame_bytes(raw[:-1], 10) is None
    assert parse_frame_bytes(b"", 10) is None


def test_header_frame_roundtrip_utf8_name_and_u64_size():
    h = TransferHeader(1, 9 * 1024**3, 120, 33554432, 288, "Vidéos")
    frame = parse_frame_bytes(encode_header_frame_bytes(h, 24300), 24267)
    assert frame.kind == "header" and frame.header == h
    assert frame.header.total_size == 9 * 1024**3


def test_header_frame_corruption_detected():
    raw = encode_header_frame_bytes(TransferHeader(1, 5, 0, 5, 1, "abc"), 100)
    bad = raw[:34] + bytes([raw[34] ^ 1]) + raw[35:]
    assert parse_frame_bytes(bad, 10) is None


def test_wrap_detects_corruption():
    w = wrap_segment(b"abc")
    assert unwrap_segment(w + b"\0" * 10) == b"abc"
    assert unwrap_segment(w[:-1] + b"x") is None
    assert unwrap_segment(w[:-1]) is None
    assert unwrap_segment(b"short") is None


def test_plan_segment_size_and_counts():
    assert plan_segment_size(24267) == 32 * 1024 * 1024
    assert plan_segment_size(100) == 60000 * 100 - 36
    assert segment_count(0, 10) == 1
    assert segment_count(10, 10) == 1
    assert segment_count(11, 10) == 2
    assert segment_k(100 - 36, 100) == 1
    assert segment_k(100 - 35, 100) == 2


def test_transfer_id_deterministic_u64():
    a = compute_transfer_id(b"m", b"seg0")
    assert a == compute_transfer_id(b"m", b"seg0")
    assert a != compute_transfer_id(b"m", b"seg1")
    assert 0 <= a < 2**64


def test_build_droplet_k1_is_chunk():
    assert build_droplet([b"\x07\x08"], 5) == b"\x07\x08"


def test_fountain_frames_decode_back_to_segment():
    stream = os.urandom(3 * 4096 + 17)
    enc = SegmentedStreamEncoder(stream, "x.bin", payload_size=512, segment_size=4096)
    assert enc.segment_count == 4
    assert enc.header.total_size == len(stream)
    for i in range(enc.segment_count):
        k = enc.k(i)
        frames = list(enc.iter_segment_frames(i, 2 * k + 10, frame_size=512 + 33))
        dec = FountainDecoder(k, 512)
        for raw in frames:
            f = parse_frame_bytes(raw, 512)
            assert f is not None
            if f.kind == "data":
                assert f.data.k == k and f.data.segment_index == i
                dec.add_droplet(f.data.seed, f.payload)
        assert dec.is_complete()
        content = unwrap_segment(bytes(dec.get_file_data()))
        assert content == stream[i * 4096:(i + 1) * 4096]


def test_header_interleave_and_seeds():
    enc = SegmentedStreamEncoder(os.urandom(2000), "n", payload_size=100, segment_size=1000)
    frames = [parse_frame_bytes(r, 100) for r in enc.iter_segment_frames(1, 125, 133)]
    assert len(frames) == 125
    kinds = [f.kind for f in frames]
    assert [i for i, k in enumerate(kinds) if k == "header"] == [0, 60, 120]
    seeds = [f.data.seed for f in frames if f.kind == "data"]
    assert seeds == list(range(1, 123))
    assert frames[0].header == enc.header
    first = [f.data.seed for f in
             (parse_frame_bytes(r, 100) for r in enc.iter_segment_frames(0, 3, 133, first_seed=50))
             if f.kind == "data"]
    assert first == [50, 51]


def test_deterministic_frames():
    stream = os.urandom(500)
    a = SegmentedStreamEncoder(stream, "n", 64, 256)
    b = SegmentedStreamEncoder(stream, "n", 64, 256)
    assert list(a.iter_segment_frames(1, 70, 97)) == list(b.iter_segment_frames(1, 70, 97))


def _sample(img, profile):
    bs = profile.block_size
    return np.ascontiguousarray(img[bs // 2::bs, bs // 2::bs, :][: profile.rows, : profile.cols])


@pytest.mark.parametrize("bpc", [1, 2, 3])
def test_protocol_pixel_roundtrip_and_v2_isolation(bpc):
    profile = replace(PROFILES["balanced"], bits_per_channel=bpc)
    proto = SegmentedProtocol(profile)
    assert proto.name == "segmented"
    total = profile.bits_per_frame // 8
    assert proto.payload_size == total - 33

    payload = os.urandom(proto.payload_size)
    dh = DataFrameHeader(0xABCDEF, 3, 10, 1000, 77, 12)
    raw = encode_data_frame_bytes(dh, payload, total)
    grid = _sample(proto.encode_frame(b"", 0, 0, frame=raw), profile)
    res = proto.decode_frame(grid)
    assert res.is_valid and res.data == payload
    assert res.frame_index == 77 and res.total_frames == 12 and res.frame_type == 1
    assert res.segmented.kind == "data" and res.segmented.data == dh

    # v2 must reject v3 grids, and v3 must reject v2 grids.
    fountain = FountainProtocol(profile)
    assert fountain.decode_frame(grid).is_valid is False
    v2_grid = _sample(fountain.encode_frame(os.urandom(fountain.bytes_per_frame), 1, 5), profile)
    assert proto.decode_frame(v2_grid).is_valid is False
    assert fountain.decode_frame(v2_grid).is_valid is True
    assert fountain.decode_frame(v2_grid).segmented is None

    hdr = TransferHeader(5, 99, 0, 99, 1, "f")
    hgrid = _sample(proto.encode_frame(b"", 0, 0, frame=encode_header_frame_bytes(hdr, total)), profile)
    hres = proto.decode_frame(hgrid)
    assert hres.is_valid and hres.frame_type == 2 and hres.segmented.header == hdr
    assert hres.frame_index is None and hres.total_frames is None


def test_registry():
    assert isinstance(get_protocol("segmented"), SegmentedProtocol)


@pytest.mark.parametrize(
    "fields",
    [
        {"k": 0},
        {"segment_count": 0, "segment_index": 0},
        {"segment_index": 10},
        {"segment_index": 11},
        {"segment_size": 0},
    ],
)
def test_parse_rejects_inconsistent_data_frames(fields):
    base = {"transfer_id": 1, "segment_index": 3, "segment_count": 10,
            "segment_size": 1000, "seed": 5, "k": 12}
    base.update(fields)
    raw = encode_data_frame_bytes(DataFrameHeader(**base), b"\x01" * 50, frame_size=83)
    assert parse_frame_bytes(raw, payload_size=50) is None


@pytest.mark.parametrize("fields", [{"segment_count": 0}, {"segment_size": 0}])
def test_parse_rejects_inconsistent_header_frames(fields):
    base = {"transfer_id": 1, "total_size": 99, "manifest_size": 0,
            "segment_size": 99, "segment_count": 1, "name": "f"}
    base.update(fields)
    raw = encode_header_frame_bytes(TransferHeader(**base), frame_size=200)
    assert parse_frame_bytes(raw, payload_size=50) is None
