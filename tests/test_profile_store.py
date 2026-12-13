import json
import time

import pytest

from hdmi_transfer.adapters.profile_store import ProfileError, ProfileStore


def profile(name="PC BNP", **overrides):
    data = {
        "name": name, "device_name": "Elgato 4K X", "device_index": 0,
        "profile": "balanced", "mode": "fountain", "bpc": 2, "preview_quality": 45,
    }
    data.update(overrides)
    return data


@pytest.fixture
def store(tmp_path):
    return ProfileStore(tmp_path / "profiles.sqlite3")


def test_create_list_get_roundtrip(store):
    created = store.create(profile())
    assert created["id"] > 0
    assert created["name"] == "PC BNP"
    assert store.get(created["id"]) == created
    assert [p["id"] for p in store.list()] == [created["id"]]


def test_name_is_required_and_unique(store):
    store.create(profile("PC BNP"))
    for name in ("", "   ", "pc bnp", " PC BNP "):
        with pytest.raises(ProfileError):
            store.create(profile(name))


@pytest.mark.parametrize("field, value", [
    ("profile", "x"), ("mode", "fast"), ("preview_quality", 50),
    ("bpc", 0), ("bpc", 6), ("bpc", True), ("bpc", 5.5), ("bpc", None),
])
def test_invalid_values_rejected(store, field, value):
    with pytest.raises(ProfileError):
        store.create(profile(**{field: value}))


def test_new_pc_defaults_to_dense_rgb_and_preserves_manual_fallback(tmp_path):
    path = tmp_path / "profiles.sqlite3"
    store = ProfileStore(path)
    pc = store.create({"name": "PC"})
    assert (pc["profile"], pc["bpc"]) == ("hd1", 5)
    store.update(pc["id"], {"profile": "balanced", "bpc": 2})
    store.update(pc["id"], {"fps": 30})
    with pytest.raises(ProfileError):
        store.update(pc["id"], {"bpc": 6})
    saved = ProfileStore(path).get(pc["id"])
    assert (saved["profile"], saved["bpc"]) == ("balanced", 2)


def test_update_changes_updated_at_and_fields(store):
    created = store.create(profile())
    time.sleep(0.01)
    updated = store.update(created["id"], {"bpc": 3, "name": "PC BNP 2"})
    assert updated["bpc"] == 3
    assert updated["name"] == "PC BNP 2"
    assert updated["mode"] == "fountain"
    assert updated["updated_at"] > created["updated_at"]
    assert store.update(9999, {"bpc": 1}) is None


def test_update_rejects_name_of_another_profile(store):
    store.create(profile("PC BNP"))
    other = store.create(profile("PC PERSO"))
    with pytest.raises(ProfileError):
        store.update(other["id"], {"name": "pc bnp"})
    assert store.update(other["id"], {"name": "PC PERSO"})["name"] == "PC PERSO"


def test_delete_active_clears_active(store):
    created = store.create(profile())
    store.set_active_id(created["id"])
    assert store.get_active_id() == created["id"]
    assert store.delete(created["id"]) is True
    assert store.get_active_id() is None
    assert store.delete(created["id"]) is False


def test_set_active_rejects_unknown_id(store):
    with pytest.raises(ProfileError):
        store.set_active_id(42)
    store.set_active_id(None)
    assert store.get_active_id() is None


def test_auto_receive_flag_persists_across_instances(tmp_path):
    first = ProfileStore(tmp_path / "profiles.sqlite3")
    assert first.get_auto_receive() is False
    first.set_auto_receive(True)
    assert ProfileStore(tmp_path / "profiles.sqlite3").get_auto_receive() is True


def test_matching_profile_ids_same_device_and_profile_only(store):
    bnp = store.create(profile("PC BNP"))
    perso = store.create(profile("PC PERSO"))
    store.create(profile("Laptop", device_name="Other card"))
    store.create(profile("4K", profile="quality"))
    time.sleep(0.01)
    newer = store.create(profile("PC JEU"))
    assert store.matching_profile_ids(bnp["id"]) == [newer["id"], perso["id"]]
    assert store.matching_profile_ids(9999) == []


def test_corrupt_database_does_not_raise(tmp_path):
    path = tmp_path / "profiles.sqlite3"
    path.write_bytes(b"this is not a sqlite database at all" * 20)
    broken = ProfileStore(path)
    assert broken.list() == []
    assert broken.get_auto_receive() is False
    assert broken.get_active_id() is None


def test_frame_rate_and_tuning_result_roundtrip(store):
    created = store.create({"name": "Sentito"})
    assert created["fps"] is None and created["tuned_at"] is None
    tuning = [{"bpc": 3, "fps": 60, "ok": True, "kbps": 1800.5}, {"bpc": 2, "fps": 60, "ok": False}]
    updated = store.update(created["id"], {
        "bpc": 3, "fps": 60, "tuned_at": 1795000000.0, "tuned_kbps": 1800.5, "tuning_json": tuning,
    })
    assert (updated["bpc"], updated["fps"], updated["tuned_kbps"]) == (3, 60, 1800.5)
    assert updated["tuning_json"] == tuning
    # A later edit of another field keeps the tuning result.
    assert store.update(created["id"], {"name": "Sentito 2"})["tuning_json"] == tuning


@pytest.mark.parametrize("value", [0, 361, "fast", True])
def test_invalid_frame_rate_rejected(store, value):
    with pytest.raises(ProfileError):
        store.create({"name": "PC", "fps": value})


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "profiles.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE profiles (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
        "device_name TEXT, device_index INTEGER, profile TEXT NOT NULL, mode TEXT NOT NULL, "
        "bpc INTEGER NOT NULL, preview_quality INTEGER NOT NULL, created_at REAL NOT NULL, "
        "updated_at REAL NOT NULL)")
    connection.execute(
        "INSERT INTO profiles (name, profile, mode, bpc, preview_quality, created_at, updated_at) "
        "VALUES ('Old PC', 'balanced', 'fountain', 2, 45, 1, 1)")
    connection.commit()
    connection.close()
    store = ProfileStore(path)
    [old] = store.list()
    assert old["redundancy_pct"] == 50
    assert old["rgb545"] is False and old["interleave"] == 1 and old["rs_rows"] == 0
    assert old["name"] == "Old PC" and old["fps"] is None
    assert store.update(old["id"], {"fps": 30})["fps"] == 30


def test_redundancy_is_per_pc_and_survives_partial_updates(store):
    left = store.create(profile("Left"))
    right = store.create(profile("Right", redundancy_pct=25))
    assert left["redundancy_pct"] == 50
    assert store.update(right["id"], {"fps": 30})["redundancy_pct"] == 25
    assert store.update(left["id"], {"redundancy_pct": 0})["redundancy_pct"] == 0
    for invalid in [True, -1, 401, 2.5, None]:
        with pytest.raises(ProfileError):
            store.update(right["id"], {"redundancy_pct": invalid})
    assert store.get(right["id"])["redundancy_pct"] == 25


def test_dense_settings_preserve_manual_choices(store):
    left = store.create(profile("Left"))
    assert left["codec"] == "fountain" and not left["align_segments"] and not left["gpu"]
    right = store.create(profile("Right", codec="zones", align_segments=True, gpu=True, interleave=4, rs_rows=16))
    saved = store.update(right["id"], {"fps": 30})
    assert saved["codec"] == "zones" and saved["align_segments"] and saved["gpu"]
    assert saved["interleave"] == 4 and saved["rs_rows"] == 16
    for value in (True, "32", 1, 65):
        with pytest.raises(ProfileError):
            store.update(right["id"], {"rs_rows": value})
    for change in ({"interleave": 3}, {"interleave": True}, {"codec": "other"}, {"gpu": "yes"}, {"align_segments": 1}, {"rgb545": 1}):
        with pytest.raises(ProfileError):
            store.update(left["id"], change)


def test_presets_rank_distinct_verified_runs_and_remember_their_settings(store):
    rows = [{"ok": True, "profile": "hd1", "bpc": 5, "fps": n, "redundancy_pct": 30,
                 "codec": "zones", "aligned": True, "interleave": 2, "kbps": 1000 * n,
                 "estimated_kbps": 1200 * n} for n in range(25, 31)]
    rows += [dict(rows[-1], kbps=1, estimated_kbps=1),
             dict(rows[-1], fps=60, probe=True, kbps=1e6),
             dict(rows[-1], fps=50, ok=False)]
    pc = store.create(profile(tuning_json=rows))
    assert [r["settings"]["fps"] for r in pc["presets"]] == [30, 29, 28, 27, 26]
    next_run = [dict(rows[0], fps=60, mixed=True, kbps=40000, estimated_kbps=50000)]
    saved = store.update(pc["id"], {"tuning_json": json.dumps(next_run)})
    best = saved["presets"][0]
    assert best["settings"]["rgb545"] and best["settings"]["align_segments"]
    assert best["code"] == "5-60-30-1-zami2"
    assert [r["settings"]["fps"] for r in saved["presets"]] == [60, 30, 29, 28, 27]
    assert store.update(pc["id"], best["settings"])["presets"] == saved["presets"]
    assert store.create(profile("Other"))["presets"] == []
