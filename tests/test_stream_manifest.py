import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hdmi_transfer.core.file_handling.stream_manifest import (
    FileSpan,
    ManifestEntry,
    ManifestError,
    UnsafePathError,
    decode_manifest,
    encode_manifest,
    file_spans,
    stream_size,
    validate_manifest_path,
)


def test_roundtrip_sorted_by_utf8_bytes():
    entries = [ManifestEntry("b/é.txt", "file", 3, 1), ManifestEntry("b/a.txt", "file", 0, 2),
               ManifestEntry("b/empty", "dir", 0, 0)]
    assert [e.path for e in decode_manifest(encode_manifest(entries))] == ["b/a.txt", "b/empty", "b/é.txt"]


def test_roundtrip_preserves_fields():
    entries = [ManifestEntry("a.bin", "file", 2**40, 1700000000123), ManifestEntry("d", "dir", 0, 5)]
    assert decode_manifest(encode_manifest(entries)) == entries


def test_encoding_layout_is_exact():
    data = encode_manifest([ManifestEntry("a", "file", 3, 4)])
    assert data == (b"\x01" + (1).to_bytes(4, "big") + b"\x01" + (1).to_bytes(2, "big") + b"a"
                    + (3).to_bytes(8, "big") + (4).to_bytes(8, "big"))
    assert encode_manifest([ManifestEntry("d", "dir", 0, 0)])[5] == 2


@pytest.mark.parametrize("bad", ["/etc/x", "a/../b", "..", "C:/x", "c:x", "\\\\srv\\x", "a\\..\\b",
                                 "CON", "dir/nul.txt", "a/b?", "a/<b>", "", "a//b", "a/./b",
                                 "a/b.", "a/b ", "a/\x01", "x" * 1025])
def test_unsafe_paths_rejected(bad):
    with pytest.raises(UnsafePathError):
        validate_manifest_path(bad)


def test_valid_path_normalized():
    assert validate_manifest_path("a\\b/c.txt") == "a/b/c.txt"
    assert validate_manifest_path("console/x") == "console/x"


def test_decode_rejects_unsafe_entry():
    data = encode_manifest([ManifestEntry("ok.txt", "file", 1, 0)]).replace(b"ok.txt", b"../xxx")
    with pytest.raises(UnsafePathError):
        decode_manifest(data)


def _raw_manifest(items):
    """Build manifest bytes verbatim (no sorting or validation)."""
    import struct
    out = bytearray(struct.pack(">BI", 1, len(items)))
    for kind, path in items:
        raw = path.encode("utf-8")
        out += struct.pack(">BH", 1 if kind == "file" else 2, len(raw)) + raw
        out += struct.pack(">QQ", 1 if kind == "file" else 0, 0)
    return bytes(out)


@pytest.mark.parametrize("items", [
    [("file", "b"), ("file", "a")],                      # not sorted
    [("file", "a"), ("file", "a")],                      # duplicate
    [("file", "a.txt"), ("file", "A.TXT")],              # case-insensitive twin
    [("file", "a"), ("file", "a-x"), ("file", "a/b")],   # file is prefix-folder
    [("file", "a"), ("dir", "a/b")],
    [("file", "A"), ("file", "a/b")],                    # case-colliding prefix
])
def test_decode_rejects_non_canonical(items):
    with pytest.raises(ManifestError):
        decode_manifest(_raw_manifest(items))


def test_decode_rejects_backslash_in_wire_path():
    with pytest.raises(ManifestError, match="backslash"):
        decode_manifest(_raw_manifest([("file", "a" + chr(92) + "b")]))


def test_decode_accepts_canonical_with_dir_and_files():
    items = [("dir", "a"), ("file", "a-x"), ("file", "a/b")]
    assert [e.path for e in decode_manifest(_raw_manifest(items))] == ["a", "a-x", "a/b"]


def test_decode_rejects_bad_version_truncation_trailing():
    good = encode_manifest([ManifestEntry("ok.txt", "file", 1, 0)])
    with pytest.raises(ManifestError):
        decode_manifest(b"\x02" + good[1:])
    with pytest.raises(ManifestError):
        decode_manifest(good[:-1])
    with pytest.raises(ManifestError):
        decode_manifest(good + b"\x00")
    with pytest.raises(ManifestError):
        decode_manifest(b"")


def test_spans_cross_file_and_segment_boundaries():
    entries = [ManifestEntry("d/a", "file", 5, 0), ManifestEntry("d/b", "file", 0, 0),
               ManifestEntry("d/c", "file", 4, 0)]
    m = 10
    assert file_spans(entries, m, 0, 12) == [FileSpan(0, 0, 10, 2)]
    assert file_spans(entries, m, 12, 17) == [FileSpan(0, 2, 12, 3), FileSpan(2, 0, 15, 2)]
    assert file_spans(entries, m, 17, 19) == [FileSpan(2, 2, 17, 2)]
    assert stream_size(entries, m) == 19


def test_dirs_produce_no_spans():
    entries = [ManifestEntry("a", "dir", 0, 0), ManifestEntry("b", "file", 3, 0)]
    assert file_spans(entries, 2, 0, 5) == [FileSpan(1, 0, 2, 3)]
    assert stream_size(entries, 2) == 5


@settings(max_examples=100, deadline=None)
@given(sizes=st.lists(st.integers(0, 50), min_size=1, max_size=8),
       manifest_size=st.integers(0, 30),
       cuts=st.lists(st.integers(0, 400), max_size=6))
def test_consecutive_ranges_tile_every_file_once(sizes, manifest_size, cuts):
    entries = [ManifestEntry(f"f{i}", "file", s, 0) for i, s in enumerate(sizes)]
    total = stream_size(entries, manifest_size)
    points = sorted({0, total, *[min(c, total) for c in cuts]})
    covered = [0] * len(sizes)
    ranges = []
    for lo, hi in zip(points, points[1:]):
        for sp in file_spans(entries, manifest_size, lo, hi):
            assert lo <= sp.stream_offset and sp.stream_offset + sp.length <= hi
            assert sp.length > 0
            ranges.append((sp.entry_index, sp.file_offset, sp.length))
            covered[sp.entry_index] += sp.length
    assert covered == sizes
    for idx in range(len(sizes)):
        parts = sorted((o, n) for i, o, n in ranges if i == idx)
        pos = 0
        for o, n in parts:
            assert o == pos
            pos += n
