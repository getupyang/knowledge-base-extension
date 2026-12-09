"""Read this Chrome profile's legacy Margin localStorage records on macOS.

Chrome keeps some old anchors in the original website's storage. Bind a
user-initiated export to its actual profile using a fresh extension-local
challenge. Open only CURRENT, MANIFEST, and active table/log files read-only.
The public result contains only Margin annotation buckets for their own site.
"""

from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
import re
import runpy
import stat
import struct
import sys
import time
from urllib.parse import urlsplit


_MAX_DB = 384 << 20
_MAX_BLOCK = 32 << 20
_MAX_RESULT = 64 << 20
_MAX_RECORDS = 100_000
_PREFIXES = ("kb_comments_", "kb_highlights_")
_LATIN_PREFIXES = tuple(b"\1" + s.encode("ascii") for s in _PREFIXES)
_WIDE_PREFIXES = tuple(b"\0" + s.encode("utf-16le") for s in _PREFIXES)
_MARKER = b"kb_portable_export_proof"
_UINT32 = 0xffffffff


class MarginBuckets(list):
    foreign_origin_buckets = 0


def _require(condition):
    if not condition:
        raise ValueError("Chrome 本地存储格式不受支持或读取时已变化。")


def _crc_table():
    table = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ (0x82f63b78 if value & 1 else 0)
        table.append(value)
    return table


_CRC = _crc_table()


def _masked_crc(data):
    crc = _UINT32
    for byte in data:
        crc = _CRC[(crc ^ byte) & 255] ^ (crc >> 8)
    crc ^= _UINT32
    return (((crc >> 15) | (crc << 17)) + 0xa282ead8) & _UINT32


def _varint(data, pos):
    number = 0
    for shift in range(0, 64, 7):
        _require(pos < len(data))
        byte = data[pos]
        pos += 1
        number |= (byte & 127) << shift
        if byte < 128:
            _require(number < 1 << 64)
            return number, pos
    raise ValueError("无效的 LevelDB 整数。")


def _slice(data, pos):
    length, start = _varint(data, pos)
    end = start + length
    _require(end <= len(data))
    return data[start:end], end


def _snappy(data):
    length, pos = _varint(data, 0)
    _require(length <= _MAX_BLOCK)
    result = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            count = 1 + (tag >> 2)
            if count > 60:
                size = count - 60
                _require(pos + size <= len(data))
                count = 1 + int.from_bytes(data[pos:pos+size], "little")
                pos += size
            _require(pos + count <= len(data) and len(result) + count <= length)
            result.extend(data[pos:pos+count])
            pos += count
            continue
        size = (1, 2, 4)[kind - 1]
        _require(pos + size <= len(data))
        distance = int.from_bytes(data[pos:pos+size], "little")
        pos += size
        if kind == 1:
            count = 4 + ((tag >> 2) & 7)
            distance |= (tag & 224) << 3
        else:
            count = 1 + (tag >> 2)
        _require(0 < distance <= len(result) and len(result) + count <= length)
        start = len(result) - distance
        pattern = result[start:start + min(count, distance)]
        result.extend((pattern * ((count + len(pattern) - 1) // len(pattern)))[:count])
    _require(len(result) == length)
    return result


def _log_records(raw):
    fragments = None
    start = 0
    while start < len(raw):
        block_end = min(start + 32768, len(raw))
        pos = start
        while pos + 7 <= block_end:
            checksum, length, kind = struct.unpack_from("<IHB", raw, pos)
            pos += 7
            if kind == 0 and length == 0:
                _require(not any(raw[pos-7:block_end]))
                pos = block_end
                break
            end = pos + length
            _require(end <= block_end and 1 <= kind <= 4)
            fragment = raw[pos:end]
            _require(_masked_crc(bytes([kind]) + fragment) == checksum)
            pos = end
            if kind == 1:
                _require(fragments is None)
                yield fragment
            elif kind == 2:
                _require(fragments is None)
                fragments = bytearray(fragment)
            else:
                _require(fragments is not None and len(fragments) + length <= _MAX_DB)
                fragments.extend(fragment)
                if kind == 4:
                    yield fragments
                    fragments = None
        _require(not any(raw[pos:block_end]))
        start = block_end
    _require(fragments is None)


def _manifest(raw):
    tables = {}
    log_number = prev_log = 0
    for record in _log_records(raw):
        pos = 0
        while pos < len(record):
            tag, pos = _varint(record, pos)
            if tag == 1:
                comparator, pos = _slice(record, pos)
                _require(comparator == b"leveldb.BytewiseComparator")
            elif tag in (2, 3, 4, 9):
                value, pos = _varint(record, pos)
                if tag == 2:
                    log_number = value
                if tag == 9:
                    prev_log = value
            elif tag == 5:
                _, pos = _varint(record, pos)
                _, pos = _slice(record, pos)
            elif tag in (6, 7):
                _, pos = _varint(record, pos)
                number, pos = _varint(record, pos)
                if tag == 6:
                    tables.pop(number, None)
                else:
                    size, pos = _varint(record, pos)
                    _, pos = _slice(record, pos)
                    _, pos = _slice(record, pos)
                    tables[number] = size
            else:
                raise ValueError("不支持此 Chrome 存储清单版本。")
    return tables, log_number, prev_log


def _entries(raw):
    _require(len(raw) >= 8)
    restarts = int.from_bytes(raw[-4:], "little")
    end = len(raw) - (restarts + 1) * 4
    _require(restarts > 0 and end >= 0)
    pos = 0
    key = b""
    while pos < end:
        shared, pos = _varint(raw, pos)
        unshared, pos = _varint(raw, pos)
        size, pos = _varint(raw, pos)
        _require(shared <= len(key) and pos + unshared + size <= end)
        key = key[:shared] + bytes(raw[pos:pos+unshared])
        pos += unshared
        yield key, memoryview(raw)[pos:pos+size]
        pos += size
    _require(pos == end)


def _table(raw):
    _require(len(raw) >= 48 and raw[-8:] == bytes.fromhex("57fb808b247547db"))
    def block(offset, size):
        end = offset + size
        _require(size <= _MAX_BLOCK and end + 5 <= len(raw) - 48)
        kind = raw[end]
        expected, = struct.unpack_from("<I", raw, end + 1)
        _require(_masked_crc(memoryview(raw)[offset:end+1]) == expected and kind in (0, 1))
        data = memoryview(raw)[offset:end]
        return _snappy(data) if kind == 1 else data

    pos = len(raw) - 48
    _, pos = _varint(raw, pos)
    _, pos = _varint(raw, pos)
    offset, pos = _varint(raw, pos)
    size, pos = _varint(raw, pos)
    _require(pos <= len(raw)-8)
    for _, handle in _entries(block(offset, size)):
        offset, pos = _varint(handle, 0)
        size, pos = _varint(handle, pos)
        _require(pos == len(handle))
        for key, value in _entries(block(offset, size)):
            _require(len(key) >= 8)
            suffix = int.from_bytes(key[-8:], "little")
            _require((suffix & 255) in (0, 1))
            yield suffix >> 8, suffix & 255, key[:-8], value


def _wal(raw):
    for record in _log_records(raw):
        _require(len(record) >= 12)
        seq, count = struct.unpack_from("<QI", record)
        pos = 12
        for index in range(count):
            _require(pos < len(record))
            tag = record[pos]
            _require(tag in (0, 1))
            key, pos = _slice(record, pos+1)
            value = b""
            if tag:
                value, pos = _slice(memoryview(record), pos)
            yield seq + index, tag, bytes(key), value
        _require(pos == len(record))


@contextmanager
def _directory(root, components):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in components:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _signature(st):
    return st.st_ino, st.st_size, st.st_mtime_ns


def _read(fd, name, maximum, *, append_only=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as f:
        before = os.fstat(f.fileno())
        _require(stat.S_ISREG(before.st_mode) and before.st_size <= maximum)
        raw = f.read(before.st_size)
        after = os.fstat(f.fileno())
        _require(len(raw) == before.st_size)
        if append_only:
            _require(after.st_size >= before.st_size)
        else:
            _require(_signature(before) == _signature(after))
        return raw, _signature(before)


def _chrome_text(data):
    _require(len(data) >= 1 and data[0] in (0, 1))
    return bytes(data[1:]).decode("latin-1" if data[0] else "utf-16le")


def _margin_key(key):
    if not key.startswith(b"_"):
        return None
    origin, sep, storage = key[1:].partition(b"\0")
    if not sep or not storage.startswith(_LATIN_PREFIXES + _WIDE_PREFIXES):
        return None
    name = _chrome_text(storage)
    return origin.decode(), name


def _wal_names(fd, first, previous):
    return sorted(name for name in os.listdir(fd) if re.fullmatch(r"[0-9]+\.log", name)
                  and (int(name[:-4]) >= first or int(name[:-4]) == previous))


def _snapshot(fd, *, marker_only):
    current, cur_stat = _read(fd, "CURRENT", 64)
    _require(re.fullmatch(rb"MANIFEST-[0-9]+\n", current))
    manifest = current[:-1].decode("ascii")
    raw, manifest_stat = _read(fd, manifest, 16 << 20)
    tables, first, previous = _manifest(raw)
    wals = _wal_names(fd, first, previous)
    _require(len(tables) + len(wals) <= 4096 and sum(tables.values()) <= _MAX_DB)
    files = {}
    for number, size in tables.items():
        name = f"{number:06}.ldb"
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            name = f"{number:06}.sst"
        files[name] = size
    result = {}
    total = kept = 0
    signatures = {"CURRENT": cur_stat, manifest: manifest_stat}
    for name in [*files, *wals]:
        raw, signatures[name] = _read(fd, name, _MAX_DB - total, append_only=name in wals)
        total += len(raw)
        if name in files:
            _require(len(raw) == files[name])
        stream = _table(raw) if name in files else _wal(raw)
        for seq, tag, key, value in stream:
            if marker_only:
                if key != _MARKER:
                    continue
                ident = _MARKER
            else:
                ident = _margin_key(key)
                if not ident:
                    continue
            prior = result.get(ident)
            if prior and prior[0] >= seq:
                continue
            length = len(value) if tag else 0
            kept += length - (len(prior[1]) if prior and prior[1] else 0)
            _require(kept <= _MAX_RESULT and len(result) <= _MAX_RECORDS)
            result[ident] = (seq, bytes(value) if tag else None)
    _require(wals == _wal_names(fd, first, previous))
    for name, sig in signatures.items():
        now = _signature(os.stat(name, dir_fd=fd, follow_symlinks=False))
        if name in wals:
            # A concurrent append leaves the captured prefix intact; a new
            # writer, truncation, or a partial final batch requires a retry.
            _require(now[0] == sig[0] and now[1] >= sig[1])
        else:
            _require(now == sig)
    return result


def _origin(url):
    parts = urlsplit(url)
    if parts.scheme == "file" and not parts.netloc:
        return ("file", "", None)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        return None
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def _validated_buckets(records):
    buckets = MarginBuckets()
    for (source, key), (_, data) in records.items():
        if data is None:
            continue
        suffix = key[len("kb_comments_"):] if key.startswith("kb_comments_") else key[len("kb_highlights_"):]
        if suffix.startswith("v2:"):
            suffix = suffix[3:]
        try:
            encoded_origin = urlsplit(source)
            origin = _origin(source)
            matches = (origin is not None and origin == _origin(suffix)
                       and encoded_origin.path in ("", "/") and not encoded_origin.query
                       and not encoded_origin.fragment and "^" not in source)
        except ValueError:
            matches = False
        if not matches:
            buckets.foreign_origin_buckets += 1
            continue
        buckets.append((source, key, _chrome_text(data)))
    return buckets


def _selected_by_local_updater(package, version):
    # This receipt is created by the interactive extension updater after
    # selecting an existing unpacked directory. No HTTP route can create it.
    try:
        with _directory(Path.home(), [".knowledge-base-extension"]) as fd:
            name = "trusted-unpacked-margin.json"
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                return False
            raw, signature = _read(fd, name, 16 << 10)
            if signature != _signature(info):
                return False
        receipt = json.loads(raw)
        return receipt == {"directory": str(package.resolve()), "version": version}
    except (OSError, ValueError):
        return False


def _release_package_matches(package):
    """Only accept the engine checkout itself or the exact shipped extension.

    The profile's ability to set a nonce alone does not prove the caller is
    Margin. For separate unpacked folders, an extra executable would give
    another extension a way to impersonate the authentic package.
    """
    release = Path(__file__).resolve().parents[1]
    if package.resolve() == release:
        return True
    if package.is_symlink() or not package.is_dir():
        return False
    collector = runpy.run_path(str(release / "scripts" / "build-store-zip"))
    try:
        expected = set(collector["collect"]())
    except SystemExit as error:
        raise ValueError("无法核验本机安装包。") from error
    version = json.loads((release / "manifest.json").read_bytes())["version"]
    if _selected_by_local_updater(package, version):
        for rel in expected:
            file = package / rel
            reference = release / rel
            if (file.resolve() != package.resolve() / rel or not file.is_file()
                    or file.stat().st_size != reference.stat().st_size
                    or file.read_bytes() != reference.read_bytes()):
                return False
        return True
    dirs = {parent for rel in expected for parent in Path(rel).parents}
    found = set()

    def inspect(folder):
        for file in folder.iterdir():
            rel = file.relative_to(package)
            if file.is_symlink():
                return False
            if file.name == ".DS_Store" and file.is_file():
                continue
            if file.is_dir():
                if rel not in dirs or not inspect(file):
                    return False
            elif rel.as_posix() in expected and file.is_file():
                reference = release / rel
                if file.stat().st_size != reference.stat().st_size or file.read_bytes() != reference.read_bytes():
                    return False
                found.add(rel.as_posix())
            else:
                return False
        return True

    return inspect(package) and found == expected


def _registered_margin(root, profile, extension_id, registration_deadline):
    allowed = {x.strip() for x in os.environ.get("MEMAI_ALLOWED_EXTENSION_IDS", "").split(",") if x.strip()}
    if allowed and extension_id not in allowed:
        return False
    # Chrome can persist the authorization nonce before it writes a newly
    # installed extension to Secure Preferences. Wait only for a missing
    # registration. A disabled extension or a mismatched package still fails.
    delay = 0.25
    with _directory(root, [profile]) as fd:
        while True:
            try:
                raw, _ = _read(fd, "Secure Preferences", 32 << 20)
                entries = json.loads(raw).get("extensions", {}).get("settings", {})
                if extension_id in entries:
                    entry = entries[extension_id]
                    break
            except FileNotFoundError:
                pass
            remaining = registration_deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 2)
    if not isinstance(entry, dict) or entry.get("disable_reasons") or entry.get("state") == 0:
        return False
    path = entry.get("path")
    if not isinstance(path, str) or not path:
        return False
    package = Path(path)
    if not package.is_absolute():
        if len(package.parts) != 2 or package.parts[0] != extension_id or ".." in package.parts:
            return False
        package = root / profile / "Extensions" / package
    return _release_package_matches(package)


def _profile(root, profile, extension_id, expected, registration_deadline):
    with _directory(root, [profile, "Local Extension Settings", extension_id]) as fd:
        proof = _snapshot(fd, marker_only=True).get(_MARKER, (0, None))[1]
    if proof is None or not hmac.compare_digest(proof, expected):
        return None
    if not _registered_margin(root, profile, extension_id, registration_deadline):
        raise ValueError("此浏览器扩展未通过 Margin 安装包核验。")
    try:
        with _directory(root, [profile, "Local Storage", "leveldb"]) as fd:
            data = _snapshot(fd, marker_only=False)
    except FileNotFoundError:
        # Missing active table/WAL means a concurrent Chrome compaction. Only
        # a genuinely absent localStorage directory represents no legacy data.
        if (root / profile / "Local Storage" / "leveldb").exists():
            raise
        return MarginBuckets()
    return _validated_buckets(data)


def read_margin_buckets(extension_id, proof):
    """Return only the matching browser profile's legacy Margin records."""
    if (sys.platform != "darwin" or not isinstance(extension_id, str)
            or not re.fullmatch("[a-p]{32}", extension_id) or not isinstance(proof, str)
            or not re.fullmatch("[0-9a-f]{32,128}", proof)):
        raise ValueError("无法识别或验证当前 Chrome 配置。")
    root = Path.home() / "Library/Application Support/Google/Chrome"
    expected = ('"' + proof + '"').encode("ascii")
    registration_deadline = time.monotonic() + 12
    for attempt in range(2):
        try:
            names = sorted(p.name for p in root.iterdir()
                           if re.fullmatch(r"Default|Profile [0-9]+", p.name) and not p.is_symlink())
            _require(len(names) <= 128)
            for name in names:
                if not (root / name / "Local Extension Settings" / extension_id).is_dir():
                    continue
                result = _profile(root, name, extension_id, expected, registration_deadline)
                if result is not None:
                    return result
        except (OSError, ValueError, UnicodeError, struct.error):
            pass
        if not attempt:
            time.sleep(0.15)
    raise ValueError("无法完整读取当前 Chrome 配置的旧版网页记录。")
