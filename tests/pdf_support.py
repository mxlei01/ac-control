"""Compare two PDFs by the document they hold, not by how their streams happen to be compressed.

ReportLab writes each page's content through the ASCII85 and Flate (zlib) filters, so the bytes of a PDF depend on
the compression library the interpreter is linked with: zlib-ng, for one, writes other bytes than zlib does.
`same_pdf` decodes every stream before it compares, so a test of a committed PDF against a fresh build holds wherever
the tests run.

Two files with equal bytes are the same document at once. Otherwise each file is read whole, and it must be sound:
each stream ends in `endstream`, the cross-reference table gives each object's offset in the file, `startxref` points
at that table and `%%EOF` ends the file. A file that fails one of these raises `ValueError`, so a damaged file, or one
with an update appended after its end, is never called the same as a sound one.

Then it compares the header, every object in its order with its number and dictionary, every stream once decoded, and
the trailer with its `/ID`. It leaves out only what follows from the compressed bytes: each stream as stored, its
`/Length`, and the offsets' values, which are checked against each file's own objects but not compared between files.

"""

from __future__ import annotations

import base64
import re
import zlib
from typing import NamedTuple

_OBJECT_START: re.Pattern[bytes] = re.compile(rb"(\d+) (\d+) obj\r?\n")
_STREAM_START: re.Pattern[bytes] = re.compile(rb">>\s*stream\r?\n")
_LENGTH: re.Pattern[bytes] = re.compile(rb"/Length (\d+)")
_FILTERS: re.Pattern[bytes] = re.compile(rb"/Filter\s*(\[[^\]]*\]|/\w+)")
_END_OBJECT: bytes = b"endobj"
# What may lie between a stream's last stored byte and its `endobj`.
_ENDSTREAM: re.Pattern[bytes] = re.compile(rb"(?:\r?\n)?endstream\r?\n")
# The file's end: the trailer, `startxref` with the table's offset, and `%%EOF` as the last line.
_TAIL: re.Pattern[bytes] = re.compile(rb"trailer\r?\n.*?startxref\r?\n(\d+)\r?\n%%EOF\r?\n?\Z", re.DOTALL)
# One entry of the cross-reference table: offset, generation, and `n` for an object in use or `f` for a free one.
_XREF_ENTRY: re.Pattern[bytes] = re.compile(rb"(\d{10}) (\d{5}) ([nf]) ?\r?\n")


class PdfObject(NamedTuple):
    """One indirect object of a PDF, with its stream decoded.

    Attributes:
        start: Its opening line, `N G obj`.
        dictionary: Its body before the stream (all of it if it has none), every `/Length` value dropped.
        stream: Its stream with the filters undone, or None if it has no stream.

    """

    start: bytes
    dictionary: bytes
    stream: bytes | None


class DecodedPdf(NamedTuple):
    """A PDF with what depends on the compressor left out.

    Attributes:
        header: Everything before the first object: the version line and the binary comment.
        objects: Every object in the order the file has them.
        trailer: From `trailer` up to `startxref`: the `/ID`, `/Info`, `/Root` and `/Size` entries.

    """

    header: bytes
    objects: tuple[PdfObject, ...]
    trailer: bytes


def _decode_stream(dictionary: bytes, raw: bytes) -> bytes:
    """Undo a stream's filters in the order its dictionary lists them.

    Args:
        dictionary: The stream's dictionary.
        raw: The stream as stored.

    Returns:
        The decoded stream. A filter other than ASCII85 and Flate (an image's DCTDecode, say) does not depend on zlib,
        so the stream is kept as it stands from that filter on.

    """
    found: re.Match[bytes] | None = _FILTERS.search(dictionary)
    names: list[bytes] = re.findall(rb"/(\w+)", found.group(1)) if found else []
    data: bytes = raw
    for name in names:
        if name == b"ASCII85Decode":
            data = base64.a85decode(data.strip(), adobe=True)
        elif name == b"FlateDecode":
            data = zlib.decompress(data)
        else:
            break
    return data


def decoded_pdf(data: bytes) -> DecodedPdf:
    """Read a PDF written as one body, with its objects one after the other, as ReportLab writes them.

    Args:
        data: The file's bytes.

    Returns:
        Its header, its objects with their streams decoded and their `/Length` values dropped, and its trailer.

    Raises:
        ValueError: If the file has no object, a stream does not end in `endstream`, anything but the cross-reference
            table follows its last object, `startxref` does not point at that table, `%%EOF` does not end the file,
            or the table does not give each object's offset.

    """
    first: re.Match[bytes] | None = _OBJECT_START.search(data)
    if first is None:
        raise ValueError("The file has no object")
    objects: list[PdfObject] = []
    starts: dict[int, int] = {}
    position: int = first.start()
    while (start := _OBJECT_START.match(data, position)) is not None:
        starts[int(start.group(1))] = start.start()
        body: int = start.end()
        end: int = data.index(_END_OBJECT, body)
        stream: re.Match[bytes] | None = _STREAM_START.search(data, body, end + len(_END_OBJECT))
        if stream is None:
            objects.append(PdfObject(start.group(0), data[body:end], None))
        else:
            dictionary: bytes = data[body : stream.start() + 2]
            length: re.Match[bytes] | None = _LENGTH.search(dictionary)
            if length is None:
                raise ValueError(f"The stream of {start.group(0)!r} has no /Length")
            raw_end: int = stream.end() + int(length.group(1))
            objects.append(
                PdfObject(
                    start.group(0),
                    _LENGTH.sub(b"/Length", dictionary),
                    _decode_stream(dictionary, data[stream.end() : raw_end]),
                )
            )
            end = data.index(_END_OBJECT, raw_end)
            if not _ENDSTREAM.fullmatch(data, raw_end, end):
                raise ValueError(f"The stream of {start.group(0)!r} does not end in endstream")
        position = end + len(_END_OBJECT)
        while position < len(data) and data[position : position + 1] in b"\r\n":
            position += 1
    if not data.startswith(b"xref", position):
        raise ValueError(f"Something other than the cross-reference table follows the last object, at {position}")
    tail: re.Match[bytes] | None = _TAIL.search(data, position)
    if tail is None:
        raise ValueError("The file does not end in a trailer, startxref and %%EOF")
    if int(tail.group(1)) != position:
        raise ValueError(f"startxref gives {int(tail.group(1))}, not the cross-reference table's offset {position}")
    offsets: list[int] = [
        int(offset) for offset, _, kind in _XREF_ENTRY.findall(data, position, tail.start()) if kind == b"n"
    ]
    if offsets != [starts[number] for number in sorted(starts)]:
        raise ValueError("The cross-reference table does not give each object's offset")
    trailer: bytes = data[tail.start() : data.rindex(b"startxref")]
    return DecodedPdf(data[: first.start()], tuple(objects), trailer)


def same_pdf(first: bytes, second: bytes) -> bool:
    """Say whether two PDFs hold the same document, whichever zlib compressed their streams.

    Args:
        first: One PDF's bytes.
        second: The other's.

    Returns:
        True if the bytes are equal, or if both files are sound and are equal once every stream is decoded and the
        stored lengths and offsets are left out.

    Raises:
        ValueError: If the bytes differ and either file cannot be read whole (see `decoded_pdf`).

    """
    return first == second or decoded_pdf(first) == decoded_pdf(second)
