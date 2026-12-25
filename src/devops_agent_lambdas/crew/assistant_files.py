"""What a file sent to Help is, judged by its content, and how many tokens reading it takes.

The browser checks files too, but only to answer sooner. Nothing here is a parser for everything: it
says which kind a file is, refuses what Claude cannot read or we do not want, and guesses the size.
AWS offers no token count for these models, so every guess is on the high side.
"""

from __future__ import annotations

import io
import math
import re
import struct
import zipfile
import zlib
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Iterator

from .. import notify

PICTURE, DOCUMENT, TEXT = "picture", "document", "text"
PDF_PAGES_MOST = 600          # the model's own limit for one request
PDF_PAGE_TOKENS = 5_000
PICTURE_TOKENS_MOST = 5_000
PICTURE_SIDE_MOST = 8_000     # pixels; Claude refuses more
LONG_TEXT = 100_000           # characters; more is sent as start, end and the lines around errors
LONG_ENDS, LONG_ERRORS, AROUND = 30_000, 40_000, 3
UNPACK_MOST = 40_000_000      # bytes unpacked from one file, so that a small one cannot keep us busy for long
BLOCK = 1_000_000             # and never more than this at once: the whole app has 512 MB
TOKENS_MOST = PDF_PAGES_MOST * PDF_PAGE_TOKENS  # more than any question can hold

# Refused by name before anything is uploaded. The content is checked again afterwards.
PROGRAMS = frozenset("""zip 7z rar gz tgz bz2 xz tar zst jar war exe msi dll com scr bat cmd ps1 vbs app dmg pkg deb rpm apk iso bin so
    dylib docm dotm xlsm xltm xlsb xlam pptm ppt pptx""".split())
HEIC = frozenset({"heic", "heif", "avif"})
PICTURES = frozenset({"png", "jpg", "jpeg", "gif", "webp"})

_ARCHIVES = (b"\x1f\x8b", b"BZh", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd")
_PROGRAMS = (b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"heif", b"avif", b"avis")


class BadFile(Exception):
    """code: password, heic, folder, program, unreadable or length (415), or big (413)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Checked:
    kind: str
    format: str
    data: bytes   # what is stored and sent: for text without secrets, and shortened when it is long
    tokens: int
    pages: int = 0
    long: bool = False


def text_tokens(text: str) -> int:
    """High on purpose: today's tokenizer makes about one token of three letters of English."""
    return math.ceil(len(text.encode("utf-8", "replace")) / 3)


def name_problem(name: str) -> str:
    """The code to refuse this name with, or ''."""
    ending = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return "program" if ending in PROGRAMS else "heic" if ending in HEIC else ""


def looks_like_picture(name: str, kind: str) -> bool:
    return kind.startswith("image/") or name.rsplit(".", 1)[-1].lower() in PICTURES


def check(name: str, data: bytes) -> Checked:
    size = _picture(data)
    if size:
        return Checked(PICTURE, size[0], data, _picture_tokens(size[1], size[2]))
    if data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS:
        raise BadFile("heic")
    if b"%PDF-" in data[:1024]:
        return _pdf(data)
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        return _office(data)
    if data.startswith(_OLE):
        return _old_office(data)
    if data.startswith(_ARCHIVES + _PROGRAMS) or data[257:262] == b"ustar":
        raise BadFile("program")
    return _text(name, data)


# --- pictures --------------------------------------------------------------------------------

def _picture_tokens(width: int, height: int) -> int:
    if not width or not height:
        return PICTURE_TOKENS_MOST
    if max(width, height) > PICTURE_SIDE_MOST:
        raise BadFile("big")
    return min(PICTURE_TOKENS_MOST, math.ceil(width * height / 750) + 10)


def _picture(data: bytes) -> tuple[str, int, int] | None:
    """(format, width, height); 0 x 0 when the size cannot be found."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return ("png", *struct.unpack(">II", data[16:24]))
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return ("gif", *struct.unpack("<HH", data[6:10]))
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ("webp", *_webp(data))
        if data.startswith(b"\xff\xd8\xff"):
            return ("jpeg", *_jpeg(data))
    except (struct.error, IndexError):
        raise BadFile("unreadable") from None
    return None


def _webp(data: bytes) -> tuple[int, int]:
    if data[12:16] == b"VP8X":
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    if data[12:16] == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    width, height = struct.unpack("<HH", data[26:30])
    return width & 0x3FFF, height & 0x3FFF


def _jpeg(data: bytes) -> tuple[int, int]:
    at = 2
    while at + 9 < len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:
            at += 1
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        else:
            at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return 0, 0


# --- documents -------------------------------------------------------------------------------

def _pdf(data: bytes) -> Checked:
    if re.search(rb"/Encrypt\s*(?:\d+\s+\d+\s+R|<<)", data):
        raise BadFile("password")
    if b"%%EOF" not in data and b"startxref" not in data:
        raise BadFile("unreadable")
    pages = _pdf_pages(data) or min(PDF_PAGES_MOST, math.ceil(len(data) / 20_000))
    if pages > PDF_PAGES_MOST:
        raise BadFile("length")
    return Checked(DOCUMENT, "pdf", data, pages * PDF_PAGE_TOKENS, pages)


def _pdf_pages(data: bytes) -> int:
    """How many pages, or 0. Newer files keep the page list in packed objects. Every byte is read once: a small file
    made to be slow stays quick."""
    found, left, at = _pages_in(data), UNPACK_MOST, 0
    while left > 0 and (at := data.find(b"/ObjStm", at)) >= 0:
        start = data.find(b"stream", at, at + 410)
        if start < 0:
            at += 7
            continue
        start = re.compile(rb"stream\r?\n?").match(data, start).end()
        at = data.find(b"endstream", start)
        at = len(data) if at < 0 else at
        try:
            unpacked = zlib.decompressobj().decompress(memoryview(data)[start:at], left)
        except zlib.error:
            continue
        left -= len(unpacked)
        found = [x + y for x, y in zip(found, _pages_in(unpacked))]
    return max(found)


def _pages_in(part: bytes) -> list[int]:
    """[page objects, the pages that the page lists count]. Bookmarks have a /Count too, so only the one that stands in
    the same << >> as /Type /Pages is meant."""
    objects, listed = 0, 0
    around: deque[list[int]] = deque(maxlen=50)  # the open << with [is it a page list, its count]
    for token in re.finditer(rb"<<|>>|/Type\s*/Page(s?)(?![A-Za-z])|/Count\s+(\d{1,9})", part):
        kind = token[0][:3]
        if kind == b"<<":
            around.append([0, 0])
        elif kind == b">>":
            is_list, count = around.pop() if around else (0, 0)
            listed = max(listed, count if is_list else 0)
        elif kind == b"/Ty" and not token[1]:
            objects += 1
        elif around:
            around[-1][0 if kind == b"/Ty" else 1] = 1 if kind == b"/Ty" else int(token[2])
    return [objects, listed]


_TAG = re.compile(rb"<[^<>!][^<>]*>")
_TEXT_END = re.compile(rb"</(?:\w{1,20}:)?si>|<(?:\w{1,20}:)?si/>")
_SHARED = re.compile(rb"<(?:\w{1,20}:)?c\b[^<>]{0,200}\bt=[\"']s[\"'][^<>]{0,200}>\s{0,20}<(?:\w{1,20}:)?v>(\d{1,8})<")


def _office(data: bytes) -> Checked:
    """A Word or Excel file of today, without macros. Every other zip file is an archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as pack:
            names = set(pack.namelist())
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise BadFile("program")
            if "word/document.xml" in names:
                form, wanted, close = "docx", r"word/[^/]+\.xml", b">"
            elif "xl/workbook.xml" in names:
                form, wanted, close = "xlsx", r"xl/worksheets/[^/]+\.xml", b"c>"
            else:
                raise BadFile("program")
            left = [UNPACK_MOST]
            # Excel keeps a text once, however many cells show it. Reading the file means reading every cell.
            shared, once, size, begun = array("I"), 0, 0, 0
            if form == "xlsx" and "xl/sharedStrings.xml" in names:
                for piece in _pieces(pack, "xl/sharedStrings.xml", b"si>", left):
                    lengths = [len(_TAG.sub(b" ", text)) for text in _TEXT_END.split(piece)]
                    lengths[0] += begun
                    begun = lengths.pop()  # the text that goes on in the next piece
                    shared.extend(lengths)
                    once += len(_TAG.sub(b" ", piece))
            cells = 0
            for name in sorted(n for n in names if re.fullmatch(wanted, n)):
                for piece in _pieces(pack, name, close, left):
                    size += len(_TAG.sub(b" ", piece))
                    if shared:
                        cells += sum(shared[n] for n in map(int, _SHARED.findall(piece)) if n < len(shared))
                    if (size + max(once, cells)) / 3 > TOKENS_MOST:
                        raise BadFile("length")
            return Checked(DOCUMENT, form, data, math.ceil((size + max(once, cells)) / 3) + 500)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError, ValueError):
        raise BadFile("unreadable") from None


def _pieces(pack: zipfile.ZipFile, name: str, close: bytes, left: list[int]) -> Iterator[bytes]:
    """One file of the pack, a block at a time, cut after `close` so that nothing we look for is cut in two."""
    rest = b""
    with pack.open(name) as part:
        while block := part.read(BLOCK):
            left[0] -= len(block)
            if left[0] < 0:
                raise BadFile("length")
            rest += block
            cut = rest.rfind(close) + len(close)
            if cut < len(close) and len(rest) < 2 * BLOCK:
                continue
            cut = cut if cut >= len(close) else len(rest)
            yield rest[:cut]
            rest = rest[cut:]
    if rest:
        yield rest


def _old_office(data: bytes) -> Checked:
    def has(name: str) -> bool:
        return name.encode("utf-16-le") in data
    if has("EncryptedPackage"):
        raise BadFile("password")
    if has("_VBA_PROJECT"):
        raise BadFile("program")
    form = "doc" if has("WordDocument") else "xls" if has("Workbook") or has("Book") else ""
    if not form:
        raise BadFile("program")
    return Checked(DOCUMENT, form, data, math.ceil(len(data) / 4))


# --- text ------------------------------------------------------------------------------------

def _text(name: str, data: bytes) -> Checked:
    # Windows tools write logs as UTF-16, and say so in the first two bytes.
    code = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = data.decode(code)
    except UnicodeDecodeError:
        raise BadFile("unreadable") from None
    if "\x00" in text or not text.strip():
        raise BadFile("unreadable")
    long = len(text) > LONG_TEXT
    text = notify.redact(text)  # all of it first: a cut in a key would hide what it is
    if long:
        text = notify.redact(shorten(text))
    if name.lower().endswith(".csv") and not long:
        return Checked(DOCUMENT, "csv", text.encode(), text_tokens(text))
    return Checked(TEXT, "txt", text.encode(), text_tokens(text), long=long)


def shorten(text: str) -> str:
    """The start, the end, and the lines around errors in between."""
    start, middle, end = text[:LONG_ENDS], text[LONG_ENDS:-LONG_ENDS], text[-LONG_ENDS:]
    lines = middle.split("\n")
    keep: list[int] = []
    room = LONG_ERRORS
    for n, line in enumerate(lines):
        if not re.search(r"error|exception|fatal|denied", line, re.IGNORECASE):
            continue
        for m in range(max(keep[-1] + 1 if keep else 0, n - AROUND), min(len(lines), n + AROUND + 1)):
            room -= min(len(lines[m]), 2_000) + 1
            if room < 0:
                break
            keep.append(m)
        if room < 0:
            break
    found = "\n".join(("[...]\n" if i and keep[i - 1] != m - 1 else "") + lines[m][:2_000] for i, m in enumerate(keep))
    return (f"[This file is long. Here are its start, the lines around errors, and its end.]\n{start}\n"
            f"[... lines are left out here ...]\n{found}\n[... lines are left out here ...]\n{end}")


# --- small files to test with -----------------------------------------------------------------

def sample(form: str) -> bytes:
    """A tiny real file that says 'ready', for the check of the installed app: picture, pdf, docx or xlsx."""
    if form == PICTURE:
        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        rows = b"".join(b"\0" + b"\x20\x60\xc0" * 64 for _ in range(64))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    if form == "pdf":
        return _sample_pdf()
    word = "http://schemas.openxmlformats.org"
    kinds = {
        "docx": ("word/document.xml", "wordprocessingml.document.main",
                 f'<w:document xmlns:w="{word}/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>ready</w:t></w:r></w:p></w:body></w:document>', {}),
        "xlsx": ("xl/workbook.xml", "spreadsheetml.sheet.main",
                 f'<workbook xmlns="{word}/spreadsheetml/2006/main" xmlns:r="{word}/officeDocument/2006/relationships">'
                 '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
                 {"xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{word}/package/2006/relationships"><Relationship Id="rId1" '
                                                f'Type="{word}/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
                  "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{word}/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr">'
                                              "<is><t>ready</t></is></c></row></sheetData></worksheet>"}),
    }
    main, kind, body, more = kinds[form]
    about = "application/vnd.openxmlformats-officedocument."
    sheet = f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{about}spreadsheetml.worksheet+xml"/>' if more else ""
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{word}/package/2006/content-types"><Default Extension="rels" '
                               'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                               f'<Override PartName="/{main}" ContentType="{about}{kind}+xml"/>{sheet}</Types>',
        "_rels/.rels": f'<Relationships xmlns="{word}/package/2006/relationships"><Relationship Id="rId1" '
                       f'Type="{word}/officeDocument/2006/relationships/officeDocument" Target="{main}"/></Relationships>',
        main: body, **more}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as pack:
        for name, text in parts.items():
            pack.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + text)
    return out.getvalue()


def _sample_pdf() -> bytes:
    say = b"BT /F1 24 Tf 20 40 Td (ready) Tj ET"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(say), say), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, starts = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        starts.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % at for at in starts)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % len(out)
