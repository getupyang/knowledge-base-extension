"""Original fixtures for the read-only legacy Chrome storage migration."""
import json
import shutil
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chrome_margin_storage as legacy


EXT = "a" * 32
PROOF = "f" * 64
ORIGIN = b"https://example.test"


def varint(number):
    raw = bytearray()
    while number > 127:
        raw.append((number & 127) + 128)
        number >>= 7
    return bytes(raw + bytes([number]))


def field(raw):
    return varint(len(raw)) + raw


def frame(data, tag=1):
    return struct.pack("<IHB", legacy._masked_crc(bytes([tag]) + data), len(data), tag) + data


def put(seq, records):
    payload = bytearray(struct.pack("<QI", seq, len(records)))
    for key, value in records:
        payload += bytes([int(value is not None)]) + field(key)
        if value is not None:
            payload += field(value)
    return frame(payload)


def profile_dir(home, profile, name, table_file=None):
    dest = home / "Library/Application Support/Google/Chrome" / profile / name
    dest.mkdir(parents=True)
    manifest = b"\x01" + field(b"leveldb.BytewiseComparator") + b"\x02\x07"
    if table_file:
        manifest += b"\x07\x01\x09" + varint(len(table_file)) + field(b"k") + field(b"z")
        (dest / "000009.ldb").write_bytes(table_file)
    (dest / "CURRENT").write_bytes(b"MANIFEST-000001\n")
    (dest / "MANIFEST-000001").write_bytes(frame(manifest))
    return dest


def block(entries):
    payload = b"".join(varint(0) + varint(len(k)) + varint(len(v)) + k + v for k, v in entries)
    return payload + struct.pack("<II", 0, 1)


def with_trailer(raw, kind):
    protected = raw + bytes([kind])
    return protected + struct.pack("<I", legacy._masked_crc(protected))


def snappy_literal(data):
    # One-byte extended literal length, and no copy instructions.
    assert 60 < len(data) <= 256
    return varint(len(data)) + b"\xf0" + bytes([len(data)-1]) + data


def sstable(entries):
    values = block([(k + struct.pack("<Q", seq << 8 | 1), v) for seq, k, v in entries])
    data = snappy_literal(values)
    table = with_trailer(data, 1)
    handle = varint(0) + varint(len(data))
    index = block([(b"z", handle)])
    footer = b"\x00\x00" + varint(len(table)) + varint(len(index))
    return table + with_trailer(index, 0) + footer.ljust(40, b"\x00") + bytes.fromhex("57fb808b247547db")


def storage_key(name, mode="latin-1"):
    prefix = b"\0" if mode == "utf-16-le" else b"\1"
    return b"_" + ORIGIN + b"\0" + prefix + name.encode(mode)


def bind(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(legacy.sys, "platform", "darwin")
    ext = profile_dir(tmp_path, "Profile 7", Path("Local Extension Settings") / EXT)
    (ext / "000007.log").write_bytes(put(1, [(legacy._MARKER, ('"' + PROOF + '"').encode())]))
    trusted = str(Path(legacy.__file__).resolve().parents[1])
    (ext.parents[1] / "Secure Preferences").write_text(json.dumps(
        {"extensions": {"settings": {EXT: {"path": trusted, "location": 4}}}}
    ))
    return ext


def test_current_profile_tables_wal_tombstones_and_origin_scope(monkeypatch, tmp_path):
    bind(monkeypatch, tmp_path)
    first = "kb_highlights_v2:https://example.test/one"
    second = "kb_comments_https://example.test/two"
    key = storage_key(first)
    second_key = storage_key(second, "utf-16-le")
    old_table = sstable([(1, key, b'\x01[{"id":0}]')])
    site = profile_dir(tmp_path, "Profile 7", "Local Storage/leveldb", old_table)
    (site / "000010.ldb").write_bytes(b"obsolete table; must not read")
    (site / "000006.log").write_bytes(put(30, [(second_key, None)]))
    (site / "000007.log").write_bytes(put(10, [
        (key, None), (second_key, b"\0" + '[{"text":"测试"}]'.encode("utf-16le")),
        (storage_key("kb_highlights_https://other.test/two"), b'\x01[]'),
        (storage_key("other_storage_key"), b"\xffmust not decode"),
    ]))
    items = legacy.read_margin_buckets(EXT, PROOF)
    assert items == [(ORIGIN.decode(), second, '[{"text":"测试"}]')]
    assert items.foreign_origin_buckets == 1
    assert legacy._masked_crc(b"123456789") == ((0xe3069283 >> 15 | 0xe3069283 << 17) + 0xa282ead8) & 0xffffffff


def test_proof_binding_precedes_any_site_read(tmp_path, monkeypatch):
    bind(monkeypatch, tmp_path)
    trace = []
    original = legacy._snapshot

    def observe(fd, *, marker_only):
        trace.append(marker_only)
        return original(fd, marker_only=marker_only)

    monkeypatch.setattr(legacy, "_snapshot", observe)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, "c" * 64)
    assert trace and all(trace)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets("../profile", PROOF)


def test_corrupt_record_fails_without_partial_results(tmp_path, monkeypatch):
    bind(monkeypatch, tmp_path)
    site = profile_dir(tmp_path, "Profile 7", "Local Storage/leveldb")
    batch = put(1, [(storage_key("kb_comments_https://example.test/x"), b"\x01[]")])
    (site / "000007.log").write_bytes(batch + batch[:-1] + b"!")
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, PROOF)


def test_matching_profile_empty_and_symlink_bounds(tmp_path, monkeypatch):
    bind(monkeypatch, tmp_path)
    assert legacy.read_margin_buckets(EXT, PROOF) == []
    fake = tmp_path / "elsewhere"
    fake.mkdir()
    directory = tmp_path / "Library/Application Support/Google/Chrome/Profile 7/Local Storage"
    directory.mkdir()
    (directory / "leveldb").symlink_to(fake)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, PROOF)


def test_fresh_nonce_in_other_extension_cannot_read_web_storage(tmp_path, monkeypatch):
    ext = bind(monkeypatch, tmp_path)
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "manifest.json").write_text('{"name":"Margin"}')
    prefs = ext.parents[1] / "Secure Preferences"
    prefs.write_text(json.dumps({"extensions": {"settings": {EXT: {"path": str(fake)}}}}))
    trace = []
    original = legacy._snapshot

    def check(fd, *, marker_only):
        trace.append(marker_only)
        return original(fd, marker_only=marker_only)

    monkeypatch.setattr(legacy, "_snapshot", check)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, PROOF)
    assert trace and all(trace)


def test_official_unpacked_package_has_no_unexpected_executables(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    release = Path(legacy.__file__).resolve().parents[1]
    collector = legacy.runpy.run_path(str(release / "scripts/build-store-zip"))
    for name in collector["collect"]():
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(release / name, dest)
    assert legacy._release_package_matches(tmp_path)
    (tmp_path / "extra.html").write_text("<script src='extra.js'></script>")
    assert not legacy._release_package_matches(tmp_path)
    (tmp_path / "extra.html").unlink()
    (tmp_path / "src/backup/backup.js").write_text("void 0")
    assert not legacy._release_package_matches(tmp_path)


def test_explicit_extension_allowlist_still_applies(tmp_path, monkeypatch):
    bind(monkeypatch, tmp_path)
    monkeypatch.setenv("MEMAI_ALLOWED_EXTENSION_IDS", "b" * 32)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, PROOF)


def test_offline_updater_receipt_still_requires_the_exact_release(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    release = Path(legacy.__file__).resolve().parents[1]
    repo = tmp_path / "other-full-checkout"
    for name in legacy.runpy.run_path(str(release / "scripts/build-store-zip"))["collect"]():
        dest = repo / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(release / name, dest)
    (repo / "README.md").write_text("A complete checkout")
    folder = home / ".knowledge-base-extension"
    folder.mkdir(parents=True)
    receipt = folder / "trusted-unpacked-margin.json"
    receipt.write_text(json.dumps({"directory": str(repo.resolve()),
                                   "version": json.loads((release / "manifest.json").read_text())["version"]}))
    receipt.chmod(0o644)
    assert not legacy._release_package_matches(repo)
    receipt.chmod(0o600)
    assert legacy._release_package_matches(repo)
    (repo / "src/backup/backup.js").write_text("void 0")
    assert not legacy._release_package_matches(repo)


@pytest.mark.parametrize("already_has_other_extensions", [False, True])
def test_new_registration_flushes_after_nonce(tmp_path, monkeypatch, already_has_other_extensions):
    ext = bind(monkeypatch, tmp_path)
    prefs = ext.parents[1] / "Secure Preferences"
    previous = prefs.read_bytes()
    if already_has_other_extensions:
        prefs.write_text('{"extensions":{"settings":{}}}')
    else:
        prefs.unlink()
    sleeps = []
    def flush(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            prefs.write_bytes(previous)
    monkeypatch.setattr(legacy.time, "sleep", flush)
    assert legacy.read_margin_buckets(EXT, PROOF) == []
    assert len(sleeps) == 2


def test_unregistered_extension_times_out_without_reading_local_storage(tmp_path, monkeypatch):
    ext = bind(monkeypatch, tmp_path)
    (ext.parents[1] / "Secure Preferences").unlink()
    clock = [0.0]
    monkeypatch.setattr(legacy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(legacy.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    original = legacy._snapshot
    def marker_only_snapshot(fd, *, marker_only):
        assert marker_only
        return original(fd, marker_only=marker_only)
    monkeypatch.setattr(legacy, "_snapshot", marker_only_snapshot)
    with pytest.raises(ValueError):
        legacy.read_margin_buckets(EXT, PROOF)
    assert 10 <= clock[0] <= 13
