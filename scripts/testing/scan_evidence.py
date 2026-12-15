# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Refuse evidence files that contain a credential, before they go public.

Usage: python scan_evidence.py [--ref REF] FILE...

Every file is checked against the patterns ``gaia.llm.failure_record.redact``
removes, and so is its name and the ``--ref`` it will be filed under. Text is
normalised first: ANSI colour codes are stripped, URL-encoding is undone,
base64 runs are decoded and scanned too, and a token broken across a line
break is joined back up. A text file is also refused if it holds a long,
random-looking string that no pattern names, since that is usually an
unlabelled key; hex hashes, UUIDs, ``sha512-`` integrity strings and API
message ids are not counted.

A file that really is an image or video (by extension and magic bytes) is
scanned as raw bytes, Latin-1 and UTF-16, so text in its metadata is caught.
Its structure is checked too, so nothing can hide after the image: a JPEG, GIF,
PNG, WebP or WebM with data after its end, a BMP or MP4/MOV whose declared
sizes don't cover the file exactly, a truncated file, a PNG with a compressed
text chunk or a private chunk, and a WebM with attached files are refused. Pixels can't be scanned, so each
image also gets a review-by-eye reminder. Every other file must be UTF-8 text;
anything else (an archive, gzip, UTF-16) is refused, since a key inside it
can't be seen. Symlinks are refused.

Exit 0 when clean, 1 when any file is refused (file and pattern named, never
the matched value), 2 when a file can't be read.
"""

import base64
import binascii
import math
import re
import struct
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

# Scan with this checkout's patterns, not whichever gaia is installed.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from gaia.llm.failure_record import matched_pattern_names  # noqa: E402

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: Animated PNG chunks: lowercase second letter, but public and registered.
APNG_CHUNKS = (b"acTL", b"fcTL", b"fdAT")


class Unscannable(Exception):
    """The file's content can't be fully read, so it can't be cleared."""


# ── Media structure ─────────────────────────────────────────────────────────


def _check_png(data):
    pos = len(PNG_SIGNATURE)
    while True:
        if pos + 8 > len(data):
            raise Unscannable("the PNG is truncated")
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        if pos + 12 + length > len(data):
            raise Unscannable("the PNG is truncated")
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"zTXt" or (
            kind == b"iTXt" and body.partition(b"\x00")[2][:1] == b"\x01"
        ):
            raise Unscannable(
                "the PNG has a compressed text chunk; re-save it without metadata"
            )
        # The case bit of a chunk type's second letter marks it private.
        if kind[1] & 0x20 and kind not in APNG_CHUNKS:
            raise Unscannable(
                "the PNG has a private chunk; re-save it without metadata"
            )
        if kind == b"IEND":
            if pos != len(data):
                raise Unscannable("the PNG has data after its end")
            return


def _check_jpeg(data):
    pos, n = 2, len(data)
    while True:
        if pos >= n:
            raise Unscannable("the JPEG is truncated")
        if data[pos] != 0xFF:
            raise Unscannable("the JPEG is malformed")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise Unscannable("the JPEG is truncated")
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            if pos != n:
                raise Unscannable("the JPEG has data after its end")
            return
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0x00 or marker == 0xD8:
            raise Unscannable("the JPEG is malformed")
        if pos + 2 > n:
            raise Unscannable("the JPEG is truncated")
        length = int.from_bytes(data[pos : pos + 2], "big")
        if length < 2 or pos + length > n:
            raise Unscannable("the JPEG is truncated")
        pos += length
        if marker == 0xDA:
            # Entropy-coded data runs to the next marker that isn't a stuffed
            # 0xFF00 or a restart marker.
            while True:
                i = data.find(b"\xff", pos)
                if i < 0 or i + 1 >= n:
                    raise Unscannable("the JPEG is truncated")
                nxt = data[i + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    pos = i + 2
                    continue
                pos = i
                break


def _gif_sub_blocks(data, pos, keep):
    out = bytearray()
    while True:
        if pos >= len(data):
            raise Unscannable("the GIF is truncated")
        size = data[pos]
        pos += 1
        if size == 0:
            return bytes(out), pos
        if pos + size > len(data):
            raise Unscannable("the GIF is truncated")
        if keep:
            out += data[pos : pos + size]
        pos += size


def _gif_table(flags):
    return 3 * (2 << (flags & 7)) if flags & 0x80 else 0


def _check_gif(data):
    """Joined extension (comment, application) text; refuses data after the end."""
    if len(data) < 13:
        raise Unscannable("the GIF is truncated")
    pos = 13 + _gif_table(data[10])
    texts = []
    while True:
        if pos >= len(data):
            raise Unscannable("the GIF is truncated")
        block = data[pos]
        pos += 1
        if block == 0x3B:
            if pos != len(data):
                raise Unscannable("the GIF has data after its end")
            return texts
        if block == 0x21:
            if pos >= len(data):
                raise Unscannable("the GIF is truncated")
            pos += 1
            text, pos = _gif_sub_blocks(data, pos, keep=True)
            texts.append(text)
        elif block == 0x2C:
            if pos + 10 > len(data):
                raise Unscannable("the GIF is truncated")
            pos += 9 + _gif_table(data[pos + 8]) + 1
            _, pos = _gif_sub_blocks(data, pos, keep=False)
        else:
            raise Unscannable("the GIF is malformed")


def _check_webp(data):
    if len(data) < 12:
        raise Unscannable("the WebP is truncated")
    end = 8 + struct.unpack("<I", data[4:8])[0]
    if end > len(data):
        raise Unscannable("the WebP is truncated")
    if end < len(data):
        raise Unscannable("the WebP has data after its end")
    pos = 12
    while pos < end:
        if pos + 8 > end:
            raise Unscannable("the WebP is truncated")
        size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        pos += 8 + size + (size & 1)
        if pos > end:
            raise Unscannable("the WebP is truncated")


def _check_bmp(data):
    if len(data) < 54:
        raise Unscannable("the BMP is truncated")
    declared, offset, dib = struct.unpack("<I4xII", data[2:18])
    if declared != len(data):
        raise Unscannable("the BMP's declared size doesn't match the file")
    if dib not in (40, 52, 56, 108, 124) or 14 + dib > len(data):
        raise Unscannable("the BMP has a header kind that can't be checked")
    width, height, _, bpp, compression = struct.unpack("<iiHHI", data[18:34])
    palette = struct.unpack("<I", data[46:50])[0]
    if compression not in (0, 3, 6):
        raise Unscannable("a compressed BMP can't be checked")
    if bpp not in (1, 4, 8, 16, 24, 32) or width <= 0 or height == 0:
        raise Unscannable("the BMP is malformed")
    masks = {3: 12, 6: 16}.get(compression, 0) if dib == 40 else 0
    colours = palette or (1 << bpp if bpp <= 8 else 0)
    pixels = ((bpp * width + 31) // 32) * 4 * abs(height)
    if offset != 14 + dib + masks + 4 * colours or offset + pixels != len(data):
        raise Unscannable("the BMP's declared sizes don't cover the file exactly")


def _check_iso_media(data):
    pos, n = 0, len(data)
    while pos < n:
        if pos + 8 > n:
            raise Unscannable("the video is truncated")
        size = struct.unpack(">I", data[pos : pos + 4])[0]
        header = 8
        if size == 1:
            if pos + 16 > n:
                raise Unscannable("the video is truncated")
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            header = 16
        elif size == 0:
            size = n - pos
        if size < header or pos + size > n:
            raise Unscannable("the video's declared box sizes don't cover the file")
        pos += size


_EBML_HEADER = 0x1A45DFA3
_SEGMENT = 0x18538067
_CLUSTER = 0x1F43B675
_ATTACHMENTS = 0x1941A469
_VOID, _CRC32 = 0xEC, 0xBF
#: Elements a Segment may hold (SeekHead, Info, Tracks, Cluster, Cues,
#: Chapters, Tags, Attachments, Void, CRC-32).
_SEGMENT_CHILDREN = {
    0x114D9B74,
    0x1549A966,
    0x1654AE6B,
    _CLUSTER,
    0x1C53BB6B,
    0x1043A770,
    0x1254C367,
    _ATTACHMENTS,
    _VOID,
    _CRC32,
}
#: Elements a Cluster may hold (Timestamp, SilentTracks, Position, PrevSize,
#: SimpleBlock, BlockGroup, EncryptedBlock, Void, CRC-32).
_CLUSTER_CHILDREN = {0xE7, 0x58D7, 0xA7, 0xAB, 0xA3, 0xA0, 0xAF, _VOID, _CRC32}


def _ebml_vint(data, pos, keep_marker):
    """(value, end, unknown size?) of the EBML variable-length integer at *pos*."""
    if pos >= len(data) or data[pos] == 0:
        raise Unscannable("the WebM is malformed")
    length = 9 - data[pos].bit_length()
    if pos + length > len(data):
        raise Unscannable("the WebM is truncated")
    value = int.from_bytes(data[pos : pos + length], "big")
    if not keep_marker:
        value &= (1 << (7 * length)) - 1
    unknown = not keep_marker and value == (1 << (7 * length)) - 1
    return value, pos + length, unknown


def _ebml_element(data, pos):
    element, pos, _ = _ebml_vint(data, pos, keep_marker=True)
    size, pos, unknown = _ebml_vint(data, pos, keep_marker=False)
    if not unknown and pos + size > len(data):
        raise Unscannable("the WebM is truncated")
    return element, pos, None if unknown else pos + size


def _check_webm(data):
    """An EBML header, then one Segment whose children cover the file exactly.

    A Segment or Cluster of unknown size (what a live recorder writes) runs
    until the next element that can't be its child, so every byte to the end
    of the file must still be a known element.
    """
    element, _, end = _ebml_element(data, 0)
    if element != _EBML_HEADER or end is None:
        raise Unscannable("the WebM is malformed")
    element, pos, seg_end = _ebml_element(data, end)
    if element != _SEGMENT:
        raise Unscannable("the WebM is malformed")
    seg_end = len(data) if seg_end is None else seg_end
    if seg_end != len(data):
        raise Unscannable("the WebM has data after its end")
    while pos < seg_end:
        element, body, end = _ebml_element(data, pos)
        if element not in _SEGMENT_CHILDREN:
            raise Unscannable("the WebM has data it can't account for")
        if element == _ATTACHMENTS:
            raise Unscannable("the WebM has attached files")
        if end is not None:
            pos = end
            continue
        if element != _CLUSTER:
            raise Unscannable("the WebM is malformed")
        pos = body
        while pos < seg_end:
            element, _, end = _ebml_element(data, pos)
            if element in _SEGMENT_CHILDREN - {_VOID, _CRC32}:
                break
            if element not in _CLUSTER_CHILDREN or end is None:
                raise Unscannable("the WebM has data it can't account for")
            pos = end
    if pos != seg_end:
        raise Unscannable("the WebM has data after its end")


def _is_png(head):
    return head.startswith(PNG_SIGNATURE)


def _is_jpeg(head):
    return head.startswith(b"\xff\xd8\xff")


def _is_gif(head):
    return head[:6] in (b"GIF87a", b"GIF89a")


def _is_riff_webp(head):
    return head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def _is_bmp(head):
    return head.startswith(b"BM")


def _is_iso_media(head):
    return head[4:8] == b"ftyp"


def _is_webm(head):
    return head.startswith(b"\x1a\x45\xdf\xa3")


#: Extension -> (magic-bytes check, structure check). A structure check
#: raises Unscannable and may return extra text blobs to scan.
MEDIA = {
    ".png": (_is_png, _check_png),
    ".jpg": (_is_jpeg, _check_jpeg),
    ".jpeg": (_is_jpeg, _check_jpeg),
    ".gif": (_is_gif, _check_gif),
    ".webp": (_is_riff_webp, _check_webp),
    ".bmp": (_is_bmp, _check_bmp),
    ".mp4": (_is_iso_media, _check_iso_media),
    ".mov": (_is_iso_media, _check_iso_media),
    ".webm": (_is_webm, _check_webm),
}


def _media_kind(path, data):
    kind = MEDIA.get(path.suffix.lower())
    return kind if kind is not None and kind[0](data[:16]) else None


# ── Text normalisation ──────────────────────────────────────────────────────

_ANSI = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (titles, hyperlinks)
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI (colours, cursor moves)
    r"|\x1b[@-_]"  # other two-byte escapes
)
#: The timestamp GitHub Actions puts at the start of every log line, with the
#: job and step names ``gh run view --log`` adds before it.
_CI_TIMESTAMP = re.compile(
    r"^(?:[^\t\n]*\t){0,2}\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?", re.M
)
_TAIL_RUN = re.compile(r"[A-Za-z0-9_\-+/=.]+$")
_HEAD_RUN = re.compile(r"[A-Za-z0-9_\-+/=.]+")
#: Most lines one token is looked for across.
JOIN_LINES = 4
#: Text kept ahead of a joined token, for patterns that need a label
#: (``Bearer …``, ``api_key=…``).
JOIN_CONTEXT_CHARS = 40
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
#: Decoded text worth scanning: a printable stretch at least this long.
_DECODED_TEXT = re.compile(r"[\t\n\r\x20-\x7e]{8,}")
_NON_ASCII = re.compile(r"[^\t\n\r\x20-\x7e]+")
#: How many leading characters of a base64 run may be a word glued to it.
BASE64_GLUE_CHARS = 16


def _url_decoded(text):
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _base64_decoded(text):
    """The readable text in each base64 run of *text*, decoded.

    Decoding starts at each of the first few characters too, so base64 glued
    to a word (``AuthZ2hw…``) still decodes from where it really begins.
    """
    for match in _BASE64_RUN.finditer(text):
        run = match.group().rstrip("=").replace("-", "+").replace("_", "/")
        for start in range(BASE64_GLUE_CHARS):
            chunk = run[start:]
            chunk = chunk[: len(chunk) - len(chunk) % 4]
            if len(chunk) < 16:
                break
            try:
                raw = base64.b64decode(chunk, validate=True)
            except (binascii.Error, ValueError):
                continue
            yield from _DECODED_TEXT.findall(raw.decode("latin-1"))


def _normalised(text):
    """*text* with colour codes and CI timestamps stripped, URL-encoding undone."""
    return _url_decoded(_CI_TIMESTAMP.sub("", _ANSI.sub("", text)))


def _joined_lines(text):
    """Each token that ends a line, glued to the lines that continue it.

    A line continues a token when it starts (after its indent) with a token
    character. Each window starts on its own line, with a little of the text
    ahead of the token, so the token keeps its word boundary and its label.
    """
    lines = [line.rstrip("\r") for line in text.split("\n")]
    windows = []
    for i, line in enumerate(lines[:-1]):
        tail = _TAIL_RUN.search(line)
        if tail is None:
            continue
        window, j = line[max(0, tail.start() - JOIN_CONTEXT_CHARS) :], i
        while j + 1 < len(lines) and j - i < JOIN_LINES - 1:
            nxt = lines[j + 1].lstrip(" \t")
            head = _HEAD_RUN.match(nxt)
            if head is None:
                break
            window += head.group()
            j += 1
            if head.end() != len(nxt):
                break
        if j > i:
            windows.append(window)
    return "\n".join(windows)


#: Kinds a joined view can't trust: ``Basic`` ending one line and any word
#: starting the next reads as an auth header.
_JOIN_UNTRUSTED = ("bearer/basic auth header",)


def _pattern_hits(text):
    """Pattern names *text* matches, however a key is encoded or broken up."""
    base = _normalised(text)
    joined = _joined_lines(base)
    hits = []
    for view, skip in (
        (base, ()),
        ("\n".join(_base64_decoded(base)), ()),
        (joined, _JOIN_UNTRUSTED),
        ("\n".join(_base64_decoded(joined)), ()),
    ):
        hits += [k for k in matched_pattern_names(view) if k not in hits + list(skip)]
    return hits


# ── Unlabelled keys ─────────────────────────────────────────────────────────

ENTROPY_KIND = "random-looking string (an unlabelled key?)"
#: '=' only as base64 padding, so ``key=value`` splits into two runs.
_CANDIDATE = re.compile(r"[A-Za-z0-9_\-+/]{24,}={0,2}")
_HEX_OR_UUID = re.compile(r"[0-9a-fA-F-]+")
#: Random by design but grant nothing: API message/request ids, and
#: Subresource Integrity hashes (``sha512-…``).
_ID_PREFIX = re.compile(
    r"(?:msg|req|toolu|srvtoolu|call|resp|run|file|batch|evt|thread|asst|step"
    r"|chatcmpl|cmpl|compl)[_-]|sha(?:1|256|384|512)-",
    re.IGNORECASE,
)
#: A hash label just before a run: ``sha256:…``, ``sha256=…``, Go's ``h1:…``.
_HASH_LABEL = re.compile(r"(?:sha(?:1|256|384|512)[:=]|h1:)$", re.IGNORECASE)
#: A key is at most this long; longer runs are encoded data, not a key.
MAX_KEY_CHARS = 128
#: A random key has a long stretch without ``_ - / +``; ``my_report_Q3_FY2026`` doesn't.
MIN_SEGMENT_CHARS = 16
#: A run this much made of words (``CreateToolhelp32Snapshot``) is a name.
_WORD = re.compile(r"[A-Z]?[a-z]{3,}")
WORDY = 0.65
#: Bits per character a run may fall below a random base62 string of its
#: length and still count as random; tuned on the false-positive corpus in
#: tests/unit/test_upload_evidence.py.
ENTROPY_SLACK = 0.5


def _entropy(text):
    counts = Counter(text)
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _random_entropy(n):
    """Expected entropy of *n* random base62 characters (Miller-Madow)."""
    return math.log2(62) - 61 / (2 * n * math.log(2))


def _is_encoded_text(run):
    """True when *run* is base64 of readable text, which the pattern scan reads."""
    chunk = run.rstrip("=")
    chunk = chunk[: len(chunk) - len(chunk) % 4]
    try:
        raw = base64.b64decode(chunk, validate=True)
    except (binascii.Error, ValueError):
        return False
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in raw)
    return bool(raw) and printable >= 0.9 * len(raw)


def looks_like_a_key(run, before=""):
    """True when *run* reads as a random key rather than a word, path or hash.

    *before* is the text just ahead of the run, where a hash label sits.
    """
    core = run.strip("=-_/+")
    if not 24 <= len(core) <= MAX_KEY_CHARS:
        return False
    if _ID_PREFIX.match(core) or _HASH_LABEL.search(before):
        return False
    if _HEX_OR_UUID.fullmatch(core):
        return False
    if not (
        re.search(r"[a-z]", core)
        and re.search(r"[A-Z]", core)
        and len(re.findall(r"[0-9]", core)) >= 2
    ):
        return False
    if core.count("/") > 2:  # a path
        return False
    if max(len(part) for part in re.split(r"[_\-/+]", core)) < MIN_SEGMENT_CHARS:
        return False
    if sum(map(len, _WORD.findall(core))) >= WORDY * len(core):
        return False
    if _is_encoded_text(core):
        return False
    return _entropy(core) >= _random_entropy(len(core)) - ENTROPY_SLACK


def _entropy_hits(text):
    base = _normalised(text)
    for view in (base, "\n".join(_base64_decoded(base))):
        for match in _CANDIDATE.finditer(view):
            before = view[max(0, match.start() - 8) : match.start()]
            if looks_like_a_key(match.group(), before):
                return [ENTROPY_KIND]
    return []


# ── Scan ────────────────────────────────────────────────────────────────────


def _byte_views(data):
    """*data* read every way a text string could sit in a binary file.

    Non-ASCII runs become a space, so a key right after a binary byte that
    decodes as a letter (byte 0xFE is ``þ`` in Latin-1) still sits on a word
    boundary, and only the file's real line breaks count as line breaks.
    """
    for view in (
        data.decode("latin-1"),
        data.decode("utf-16-le", errors="replace"),
        data[1:].decode("utf-16-le", errors="replace"),
    ):
        yield _NON_ASCII.sub(" ", view)


def _media_scan(data, check):
    """(pattern hits, reason it can't be cleared or None) for a media file."""
    problem = None
    blobs = [data]
    try:
        blobs += check(data) or []
    except Unscannable as e:
        problem = str(e)
    hits = []
    for blob in blobs:
        for view in _byte_views(blob):
            hits += [k for k in _pattern_hits(view) if k not in hits]
    return hits, problem


def _refuse(message):
    print(f"blocked: {message}", file=sys.stderr)


def main(argv):
    ref = None
    if argv[:1] == ["--ref"]:
        if len(argv) < 2:
            print("usage: scan_evidence.py [--ref REF] FILE...", file=sys.stderr)
            return 2
        ref, argv = argv[1], argv[2:]
    if not argv:
        print("usage: scan_evidence.py [--ref REF] FILE...", file=sys.stderr)
        return 2
    refused = 0
    if ref is not None:
        for kind in _pattern_hits(ref):
            refused += 1
            _refuse(f"the ref contains a {kind}; pick a plain ref like pr-1234")
    for index, name in enumerate(argv, 1):
        path = Path(name)
        # A name that matches is never echoed: it is the secret.
        name_hits = _pattern_hits(path.name)
        if name_hits:
            refused += len(name_hits)
            for kind in name_hits:
                _refuse(f"file {index} of {len(argv)} has a {kind} in its name")
            continue
        if path.is_symlink():
            refused += 1
            _refuse(f"{path} is a symlink; pass the file it points to")
            continue
        try:
            data = path.read_bytes()
        except OSError as e:
            print(f"error: cannot read {path} to scan it: {e}", file=sys.stderr)
            return 2
        media = _media_kind(path, data)
        if media is not None:
            hits, problem = _media_scan(data, media[1])
            for kind in hits:
                refused += 1
                _refuse(f"{path} has a {kind} in its metadata or embedded text")
            if problem:
                refused += 1
                _refuse(f"{path} can't be scanned: {problem}")
            if not hits and not problem:
                print(
                    f"review by eye before sharing: {path} (its metadata was "
                    "scanned, its pixels can't be; check for keys, tokens, emails "
                    "and personal data)",
                    file=sys.stderr,
                )
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is None or "\x00" in text:
            refused += 1
            _refuse(
                f"{path} is not UTF-8 text (an archive, gzip or UTF-16?), "
                "so it can't be scanned; upload it unpacked or re-saved as UTF-8"
            )
            continue
        for kind in _pattern_hits(text) + _entropy_hits(text):
            refused += 1
            _refuse(f"{path} contains a {kind}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
