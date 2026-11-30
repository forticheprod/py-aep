"""Read footage metadata from media-file headers.

After Effects caches footage metadata (dimensions, duration, frame rate, alpha,
audio) in the `.aep` `sspc` chunk and does NOT re-read the media on open. So a
newly created `FileSource` must carry correct values; this module extracts them
from the source file's header. Parsers are added per format.

This reads external media files (not `.aep` chunks), so `struct` is used here.
"""

from __future__ import annotations

import io
import json
import lzma
import math
import re
import struct
import zlib
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import IO, TYPE_CHECKING, NamedTuple, cast

if TYPE_CHECKING:
    from typing import Any, Callable, Iterator


class MediaInfo(NamedTuple):
    """Footage metadata read from a media-file header."""

    width: int = 0
    height: int = 0
    duration: float = 0.0
    """Raw media duration in seconds (0 for a still image)."""
    frame_rate: float = 0.0
    """Native frame rate in fps (0 for stills and audio-only media)."""
    has_alpha: bool = False
    has_audio: bool = False
    audio_sample_rate: float = 0.0
    pixel_aspect: float = 1.0
    bit_depth: int = 8
    """Bits per channel (8, 16, 32). Read for PSD/PSB, TIFF, DPX/Cineon and
    HEIF."""
    layer_count: int = 0
    """Number of layers as After Effects counts them: a PSD/PSB's layer
    records (0 for a flattened document); for a TIFF the layers of its
    Photoshop layer data (tag 37724), else 1 when it has an alpha sample and
    0 when it has none (AE 2026)."""
    color_mode: int = 0
    """The Photoshop colour mode of a PSD/PSB, or the one a TIFF reads as
    (PSD/PSB and TIFF only): 0 bitmap, 1 grayscale, 2 indexed, 3 RGB,
    4 CMYK, 9 Lab."""
    pixel_channels: int = 0
    """Channels in the pixel buffer whose size AE caches (PSD/PSB and TIFF):
    the colour channels, plus one for the transparency of a PSD's layers, or
    a TIFF's alpha sample or Photoshop layer data (AE 2026: 2 for a layered
    gray PSD, 4 for CMYK; a flattened PSD's alpha channel does not count).
    0 for other formats."""
    icc_profile: bytes | None = None
    """The ICC color profile the file embeds, for the formats that can carry
    one (PNG, JPEG, TIFF, PSD/PSB). After Effects records it in the footage
    `LIST:CLRS` and shows it as "Embedded"; `None` means the file carries
    none, and AE assigns a profile instead."""
    depth: int = 0
    """The pixel depth After Effects caches for the footage (`sspc` byte 0x3E,
    see `SspcChunk.depth`); 0 for media without video."""
    compression: int = 0
    """OpenEXR only: the (first part's) compression code."""
    channel_names: tuple[str, ...] = ()
    """OpenEXR only: every channel, those of a named part of a multi-part
    file prefixed with the part's name (`"Z.A"`)."""
    frames: int | None = None
    """MXF and MPEG streams only: the duration in frames (samples for
    audio-only media), the exact count AE stores over the rate; `None` for
    the formats whose duration is stored as a reduced fraction."""
    audio_channels: int = 0
    """MXF and MPEG streams only: the sound channels AE records
    (`SspcChunk.audio_channels`, at most two; 0 without audio)."""
    field_order: int = 0
    """MXF and MPEG streams only: 0 for progressive footage, 1 for upper
    field first, 2 for lower field first, as AE sets the footage field
    separation."""
    field_label: bool = False
    """MXF and MPEG streams only: whether AE tags the footage with its field
    label (`SspcChunk.field_tag`): every MXF picture, pictures AE gives a
    field order, and the progressive MPEG-2 pictures of
    `_mpeg2_field_label`."""
    timecode_start: int = 0
    """MXF and MPEG streams only: the start timecode, in frames (0 without a
    timecode; an MPEG-1 system stream's first GOP time code)."""
    timecode_drop_frame: bool = True
    """The drop-frame flag AE stores with the start timecode: an MXF
    picture's or MPEG-1 system stream's own, 1 for everything else (AE
    2026)."""
    pixel_aspect_terms: tuple[int, int] = (0, 0)
    """MXF and MPEG streams only: the dividend and divisor AE stores for
    `pixel_aspect`, unreduced where AE writes them so (768/702 for D1/DV
    PAL, 10909/10000 for an MPEG-1 system stream's 12/11); `(0, 0)` for
    every other format."""


#: AE's depth for grayscale pixels by bits per sample (AE 2026 imports of
#: grayscale PNG, TIFF and PSD files).
_GRAY_DEPTHS = {1: 1, 2: 34, 4: 36, 8: 40, 16: -16, 32: -32}


def _color_depth(has_alpha: bool, bits_per_channel: int) -> int:
    """AE's depth for RGB pixels, or RGBA when `has_alpha` (24 / 48 / 96 and
    32 / 64 / 128 at 8 / 16 / 32 bits per channel)."""
    return (4 if has_alpha else 3) * bits_per_channel


def _image_depth(has_alpha: bool, bits: int, *, gray: bool, indexed: bool) -> int:
    """AE's depth for a TIFF or Photoshop image: RGB(A), except that without
    alpha a grayscale one stays gray (bilevel: 0) and an indexed one keeps
    its bits per sample (AE 2026)."""
    if has_alpha or not (gray or indexed):
        return _color_depth(has_alpha, bits)
    if indexed:
        return bits
    return 0 if bits == 1 else _GRAY_DEPTHS.get(bits, 0)


class _BoundedReader:
    """A read-only binary file whose reads never ask for more than the bytes
    left in it.

    A file object allocates the size it is asked for before reading, so a
    corrupt size field (`0xFFFFFFF0` in a 36-byte EXR) made `read(size)`
    allocate 4 GB. Clamped, every probe's memory stays proportional to the
    file. A seek before the start raises `ValueError`, as `io.BytesIO` does.
    """

    def __init__(self, fp: IO[bytes]) -> None:
        self._fp = fp
        self._size = fp.seek(0, io.SEEK_END)
        fp.seek(0)

    def read(self, size: int | None = -1) -> bytes:
        left = max(self._size - self._fp.tell(), 0)
        if size is None or size < 0 or size > left:
            size = left
        return self._fp.read(size)

    def readline(self, size: int | None = -1) -> bytes:
        return self._fp.readline(-1 if size is None else size)

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._fp)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._fp.tell()}.get(whence, self._size)
        if base + offset < 0:
            raise ValueError(f"negative seek position {base + offset}")
        return self._fp.seek(offset, whence)

    def tell(self) -> int:
        return self._fp.tell()


def read_bounded(fp: IO[bytes], size: int) -> bytes:
    """`fp.read(size)`, never asking for more than the bytes left after the
    stream position (see `_BoundedReader` for why)."""
    here = fp.tell()
    end = fp.seek(0, io.SEEK_END)
    fp.seek(here)
    return fp.read(max(min(size, end - here), 0))


def probe_media(file: Path, data: bytes | None = None) -> MediaInfo:
    """Read footage metadata from a media file's header.

    Args:
        file: Path to the source media file (drives the format dispatch).
        data: The file's bytes, if the caller already read them; probed
            in memory instead of re-reading `file`.

    Raises:
        NotImplementedError: If header probing is not implemented for the
            file's extension.
        ValueError: If the file is not a valid file of its format, or is
            truncated or malformed.
    """
    suffix = file.suffix.lower()
    parser = _PARSERS.get(suffix)
    if parser is None:
        raise NotImplementedError(
            f"Media-header probing is not implemented for {suffix!r}. "
            f"Supported: {', '.join(sorted(_PARSERS))}."
        )
    # The parsers trust the header layout; a truncated or corrupt file would
    # otherwise surface as a raw struct.error / IndexError from deep inside
    # one of them, and a corrupt size field as an OverflowError from a read
    # or seek beyond what Python can index.
    try:
        if data is not None:
            return parser(io.BytesIO(data))
        with file.open("rb") as fp:
            return parser(cast("IO[bytes]", _BoundedReader(fp)))
    except (struct.error, IndexError, OverflowError) as exc:
        raise ValueError(
            f"{file.name}: truncated or malformed {suffix} file ({exc})"
        ) from exc


# ---------------------------------------------------------------------------
# PNG - IHDR (still image)
# ---------------------------------------------------------------------------

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _probe_png(fp: IO[bytes]) -> MediaInfo:
    sig = fp.read(8)
    if sig != _PNG_SIGNATURE:
        raise ValueError("Not a valid PNG file (bad signature)")
    # First chunk must be IHDR: length(4) "IHDR"(4) width(4) height(4) bitdepth(1) colortype(1)
    fp.read(4)  # IHDR length
    if fp.read(4) != b"IHDR":
        raise ValueError("PNG missing IHDR chunk")
    width, height = struct.unpack(">II", fp.read(8))
    bit_depth = fp.read(1)[0]
    color_type = fp.read(1)[0]
    # color_type bit 2 (value 4) means an alpha channel (types 4 and 6).
    has_alpha = bool(color_type & 4)
    fp.seek(7, 1)  # rest of IHDR (compression/filter/interlace) + its CRC
    has_trns, icc_profile = _png_color_chunks(fp)
    # AE keeps grayscale gray and expands a palette to RGBA at any bit depth;
    # a `tRNS` chunk adds alpha without changing the depth (AE 2026).
    if color_type == 0:
        depth = _GRAY_DEPTHS.get(bit_depth, 0)
    elif color_type == 3:
        depth = _color_depth(True, 8)
    else:
        depth = _color_depth(has_alpha, bit_depth)
    return MediaInfo(
        width=width,
        height=height,
        has_alpha=has_alpha or has_trns,
        icc_profile=icc_profile,
        depth=depth,
    )


def _png_color_chunks(fp: IO[bytes]) -> tuple[bool, bytes | None]:
    """The `tRNS` presence and `iCCP` profile of a PNG, if any.

    AE reports alpha for a `tRNS`-carrying PNG of colour type 0, 2 and 3 alike:
    the chunk names a transparent colour, or per-palette-entry alpha, for the
    types that have no alpha channel of their own. `fp` must be positioned at
    the first chunk after IHDR. Both chunks precede the image data, so the
    scan stops there.
    """
    has_trns = False
    icc_profile = None
    while True:
        header = fp.read(8)
        if len(header) < 8:
            break
        length, chunk_type = struct.unpack(">I4s", header)
        if chunk_type in (b"IDAT", b"IEND"):
            break
        if chunk_type == b"tRNS":
            has_trns = True
        elif chunk_type == b"iCCP":
            icc_profile = _png_iccp(fp.read(length))
            fp.seek(4, 1)  # CRC
            continue
        fp.seek(length + 4, 1)  # chunk body + CRC
    return has_trns, icc_profile


def _png_iccp(body: bytes) -> bytes | None:
    """The profile in an `iCCP` chunk: a name, NUL, compression method, then
    the deflated profile. An unreadable one counts as absent, the way AE
    treats it."""
    split = body.find(b"\x00")
    if split < 0 or body[split + 1 : split + 2] != b"\x00":  # 0 = deflate
        return None
    try:
        return zlib.decompress(body[split + 2 :])
    except zlib.error:
        return None


# ---------------------------------------------------------------------------
# WAV - RIFF fmt + data (audio only)
# ---------------------------------------------------------------------------


#: `RF64` and `BW64` carry the same WAVE payload as `RIFF` but move the 64-bit
#: sizes into a `ds64` chunk, which lets them exceed 4 GB. AE imports both.
_WAV_RIFF_IDS = (b"RIFF", b"RF64", b"BW64")


def _probe_wav(fp: IO[bytes]) -> MediaInfo:
    riff_id = fp.read(4)
    if riff_id not in _WAV_RIFF_IDS:
        raise ValueError("Not a valid WAV file (missing RIFF)")
    fp.read(4)  # RIFF chunk size (0xFFFFFFFF for RF64; the real one is in ds64)
    if fp.read(4) != b"WAVE":
        raise ValueError("Not a valid WAV file (missing WAVE)")
    fp.seek(0, 2)
    file_size = fp.tell()
    fp.seek(12)
    sample_rate = 0
    byte_rate = 0
    data_size = 0
    ds64_data_size = 0
    while True:
        header = fp.read(8)
        if len(header) < 8:
            break
        chunk_id, chunk_size = struct.unpack("<4sI", header)
        if chunk_id == b"fmt ":
            fmt = fp.read(chunk_size)
            # audio_format(2) channels(2) sample_rate(4) byte_rate(4) ...
            sample_rate, byte_rate = struct.unpack("<II", fmt[4:12])
        elif chunk_id == b"ds64":
            # riffSize(8) dataSize(8) sampleCount(8) tableLength(4) ...
            body = fp.read(chunk_size)
            if len(body) >= 16:
                ds64_data_size = struct.unpack("<Q", body[8:16])[0]
        elif chunk_id == b"data":
            data_size = ds64_data_size or chunk_size
            # A writer streaming to a pipe cannot seek back to patch the size,
            # so it leaves 0xFFFFFFFF behind. Trust the bytes that are actually
            # present instead - AE takes the declared size at face value and
            # reports a 6-hour duration, which is not worth reproducing.
            start = fp.tell()
            if data_size == 0xFFFFFFFF or start + data_size > file_size:
                data_size = file_size - start
            break
        else:
            fp.seek(chunk_size + (chunk_size & 1), 1)  # chunks are word-aligned
    duration = data_size / byte_rate if byte_rate else 0.0
    return MediaInfo(
        duration=duration,
        has_audio=True,
        audio_sample_rate=float(sample_rate),
    )


# ---------------------------------------------------------------------------
# AIFF / AIFC - IFF COMM chunk (audio only)
# ---------------------------------------------------------------------------


def _read_extended(b: bytes) -> float:
    """Decode an 80-bit IEEE-754 extended float (big-endian, AIFF sampleRate)."""
    exp = (b[0] << 8 | b[1]) & 0x7FFF
    mant = int.from_bytes(b[2:10], "big")
    if exp == 0 and mant == 0:
        return 0.0
    sign = -1.0 if b[0] & 0x80 else 1.0
    # The 64-bit mantissa carries an explicit integer bit (bit 63).
    return sign * mant * 2.0 ** (exp - 16383 - 63)


def _probe_aiff(fp: IO[bytes]) -> MediaInfo:
    if fp.read(4) != b"FORM":
        raise ValueError("Not a valid AIFF/AIFC file (missing FORM)")
    fp.read(4)  # FORM chunk size
    form_type = fp.read(4)
    if form_type not in (b"AIFF", b"AIFC"):
        raise ValueError("Not a valid AIFF/AIFC file (bad form type)")
    while True:
        header = fp.read(8)
        if len(header) < 8:
            break
        chunk_id, chunk_size = struct.unpack(">4sI", header)
        if chunk_id == b"COMM":
            body = fp.read(chunk_size)
            # numChannels(2) numSampleFrames(4) sampleSize(2) sampleRate(10)
            num_frames = struct.unpack(">I", body[2:6])[0]
            sample_rate = _read_extended(body[8:18])
            duration = num_frames / sample_rate if sample_rate else 0.0
            return MediaInfo(
                duration=duration,
                has_audio=True,
                audio_sample_rate=sample_rate,
            )
        # AIFF chunks are word-aligned (an odd size has a trailing pad byte).
        fp.seek(chunk_size + (chunk_size & 1), 1)
    return MediaInfo(has_audio=True)


# ---------------------------------------------------------------------------
# EXR - header attributes (still image; sequences handled by the caller)
# ---------------------------------------------------------------------------

_EXR_MAGIC = b"\x76\x2f\x31\x01"


def _read_cstr(fp: IO[bytes]) -> bytes:
    out = bytearray()
    while True:
        b = fp.read(1)
        if b in (b"", b"\x00"):
            return bytes(out)
        out += b


#: Version-field flag of a multi-part EXR (one header per part, then a 0 byte).
_EXR_MULTIPART = 0x1000


def _probe_exr(fp: IO[bytes]) -> MediaInfo:
    if fp.read(4) != _EXR_MAGIC:
        raise ValueError("Not a valid EXR file (bad magic)")
    multipart = bool(struct.unpack("<I", fp.read(4))[0] & _EXR_MULTIPART)
    parts = [_read_exr_header(fp)]
    while multipart:
        if fp.read(1) in (b"", b"\x00"):  # the empty header ends the list
            break
        fp.seek(-1, 1)
        parts.append(_read_exr_header(fp))
    first = parts[0]
    has_alpha = any(c in ("A", "a") for c in first.get("channels", ()))
    channel_names = tuple(
        f"{part['name']}.{c}" if part.get("name") else c
        for part in parts
        for c in part.get("channels", ())
    )
    # AE reads OpenEXR as 32-bit float, half-float channels included. Its
    # footage size and alpha come from the first part. A luminance-only part
    # (a lone Y channel) reads as float grayscale (AE 2026: exr/y.exr caches
    # depth -32; Y + A reads as RGBA float, 128).
    first_channels = set(first.get("channels", ()))
    luminance_only = (
        not has_alpha and "Y" in first_channels and not first_channels & {"R", "G", "B"}
    )
    return MediaInfo(
        width=first.get("width", 0),
        height=first.get("height", 0),
        has_alpha=has_alpha,
        pixel_aspect=first.get("pixel_aspect", 1.0),
        frame_rate=first.get("frame_rate", 0.0),
        depth=_GRAY_DEPTHS[32] if luminance_only else _color_depth(has_alpha, 32),
        compression=first.get("compression", 0),
        channel_names=channel_names,
    )


def _read_exr_header(fp: IO[bytes]) -> dict[str, Any]:
    """The attributes `_probe_exr` uses from one EXR part header."""
    out: dict[str, Any] = {}
    while True:
        name = _read_cstr(fp)
        if not name:  # empty name terminates the header
            return out
        _read_cstr(fp)  # attribute type
        size = struct.unpack("<I", fp.read(4))[0]
        value = fp.read(size)
        # AE sizes EXR footage by the displayWindow (canvas), not the
        # dataWindow (actual pixel-data extent, which may be cropped/oversized).
        if name == b"displayWindow":
            x_min, y_min, x_max, y_max = struct.unpack("<iiii", value)
            out["width"] = x_max - x_min + 1
            out["height"] = y_max - y_min + 1
        elif name == b"channels":
            out["channels"] = _exr_channel_names(value)
        elif name == b"compression":
            out["compression"] = value[0]
        elif name == b"name":
            out["name"] = value.rstrip(b"\x00").decode("utf-8", "replace")
        elif name == b"pixelAspectRatio":
            out["pixel_aspect"] = struct.unpack("<f", value)[0]
        elif name == b"framesPerSecond":
            num, den = struct.unpack("<ii", value)
            out["frame_rate"] = num / den if den else 0.0


def _exr_channel_names(value: bytes) -> list[str]:
    """A chlist is a sequence of null-terminated channel names, each followed
    by 16 bytes of channel data, terminated by an empty name."""
    names = []
    pos = 0
    while pos < len(value):
        end = value.find(b"\x00", pos)
        if end <= pos:  # empty name -> end of list
            break
        names.append(value[pos:end].decode("utf-8", "replace"))
        pos = end + 1 + 16  # skip name terminator + 16-byte channel descriptor
    return names


# ---------------------------------------------------------------------------
# TIFF - IFD tags (still image)
# ---------------------------------------------------------------------------


# Colour channels per TIFF PhotometricInterpretation; a sample beyond them is
# alpha. Modes: 0/1 bilevel+greyscale, 2 RGB, 3 palette, 5 CMYK, 6 YCbCr.
_TIFF_BASE_CHANNELS = {0: 1, 1: 1, 2: 3, 3: 1, 5: 4, 6: 3}

# Struct codes for the IFD value types BigTIFF stores dimensions in.
_BIGTIFF_VALUE_FMT = {3: "H", 4: "I", 16: "Q"}


#: TIFF tag 34675: the embedded ICC profile.
_TIFF_ICC_TAG = 0x8773

#: TIFF tag 37724: Photoshop's layer data (a layered TIFF saved by Photoshop).
_TIFF_PHOTOSHOP_LAYERS_TAG = 0x935C

#: The signature tag 37724 opens with, ahead of PSD additional-info blocks.
_PHOTOSHOP_DATA_HEADER = b"Adobe Photoshop Document Data Block\x00"

#: The Photoshop colour mode a TIFF reads as, per PhotometricInterpretation
#: (a 1-bit grayscale TIFF is bitmap; CIELab is Lab). Measured on AE 2026
#: (footage_depth.aep, photoshop_modes.aep).
_TIFF_COLOR_MODES = {0: 1, 1: 1, 2: 3, 3: 2, 5: 4, 8: 9}


def _tiff_photoshop_layer_count(
    fp: IO[bytes], en: str, offset: int, length: int
) -> int:
    """The layer count of a TIFF's Photoshop layer data (tag 37724).

    The tag holds PSD additional-information blocks in the TIFF's byte order
    (a little-endian file reverses every 4-character code: `MIB8ryaL`). The
    `Layr` block (`Lr16`/`Lr32` at 16/32 bits) opens with the signed layer
    count. 0 when no such block is found.
    """
    if length < len(_PHOTOSHOP_DATA_HEADER):
        return 0
    end = offset + length
    fp.seek(offset)
    if fp.read(len(_PHOTOSHOP_DATA_HEADER)) != _PHOTOSHOP_DATA_HEADER:
        return 0
    while fp.tell() + 12 <= end:
        head = fp.read(12)
        signature, key = head[:4], head[4:8]
        if en == "<":
            signature, key = signature[::-1], key[::-1]
        if signature != b"8BIM":
            break
        block_len = struct.unpack(en + "I", head[8:12])[0]
        if key in _LAYER_RECORD_KEYS:
            count_raw = fp.read(2)
            if len(count_raw) < 2:
                return 0
            count: int = struct.unpack(en + "h", count_raw)[0]
            return abs(count)
        fp.seek(block_len + (-block_len % 4), 1)
    return 0


def _tiff_media_info(
    fp: IO[bytes],
    en: str,
    width: int,
    height: int,
    samples: int,
    bits: int,
    bits_offset: int | None,
    photometric: int,
    extra_alpha: bool,
    icc_span: tuple[int, int] | None,
    photoshop_span: tuple[int, int] | None,
) -> MediaInfo:
    """`MediaInfo` of a classic TIFF or a BigTIFF, from its first IFD's tags;
    the values stored by offset (`bits_offset`, and the `(offset, length)`
    spans of the ICC profile and the Photoshop layer data) are read here.

    AE 2026 gives a TIFF alpha for a sample beyond its colour channels, or for
    Photoshop layer data (whose layers can be transparent), and not otherwise.
    Without alpha a grayscale TIFF stays gray (bilevel: depth 0) and a palette
    stays indexed; CMYK and YCbCr read as RGB. `pixel_channels` counts the
    colour channels plus one for an extra sample marked as alpha
    (`extra_alpha`: ExtraSamples 1 or 2, not 0 = unspecified) or for
    Photoshop layer data. `photoshop_layers` is the layer count of that data
    (tag 37724), `None` when the file has none; without it AE counts an
    image with an alpha sample as one layer.
    """
    if bits_offset is not None:
        fp.seek(bits_offset)
        bits = struct.unpack(en + "H", fp.read(2))[0]
    icc_profile = None
    if icc_span is not None:
        fp.seek(icc_span[0])
        icc_profile = fp.read(icc_span[1])
    photoshop_layers = None
    if photoshop_span is not None:
        photoshop_layers = _tiff_photoshop_layer_count(fp, en, *photoshop_span)
    if not 1 <= bits <= 64:
        raise ValueError(f"Not a valid TIFF file ({bits} bits per sample)")
    if photometric in (0, 1, 3) and 1 < bits < 8:
        # AE 2026 reads a 2- or 4-bit grayscale or palette TIFF as 8 bits:
        # depth 40 (gray) / 8 (palette), an 8-bit opti and a byte-per-pixel
        # cached size (synthetic tif_g2/g4/pal4 vs AE's import). Bilevel
        # (1-bit) stays as it is.
        bits = 8
    layered = photoshop_layers is not None
    base = _TIFF_BASE_CHANNELS.get(photometric, 3)
    has_alpha = samples > base or layered
    depth = _image_depth(
        has_alpha, bits, gray=photometric in (0, 1), indexed=photometric == 3
    )
    # A palette image's alpha sample is not counted in the opti channels,
    # layer count or cached size, unlike a grayscale or RGB one (AE 2026:
    # an 8-bit palette TIFF with an ExtraSamples alpha records 1 channel,
    # 0 layers and w * h bytes; gray + alpha records 2 channels, 1 layer).
    counted_alpha = extra_alpha and photometric != 3
    return MediaInfo(
        width=width,
        height=height,
        has_alpha=has_alpha,
        icc_profile=icc_profile,
        depth=depth,
        bit_depth=bits,
        layer_count=photoshop_layers or int(counted_alpha),
        color_mode=0 if bits == 1 else _TIFF_COLOR_MODES.get(photometric, 3),
        pixel_channels=base + 1 if counted_alpha or layered else base,
    )


def _probe_bigtiff(fp: IO[bytes], en: str) -> MediaInfo:
    """Probe a BigTIFF (magic 43): 8-byte offsets and 20-byte IFD entries.

    AE reads BigTIFF, so returning 0x0 would write an unusable footage item.
    """
    if struct.unpack(en + "H", fp.read(2))[0] != 8:
        raise ValueError("Unsupported BigTIFF offset size (expected 8)")
    fp.read(2)  # reserved, always 0
    fp.seek(struct.unpack(en + "Q", fp.read(8))[0])
    width = height = 0
    samples = bits = 1
    photometric = 2
    extra_alpha = False
    bits_offset: int | None = None
    icc_span: tuple[int, int] | None = None
    photoshop_span: tuple[int, int] | None = None
    for _ in range(struct.unpack(en + "Q", fp.read(8))[0]):
        entry = fp.read(20)
        if len(entry) < 20:
            break
        tag, typ = struct.unpack(en + "HH", entry[:4])
        length = struct.unpack_from(en + "Q", entry, 4)[0]
        if tag == _TIFF_ICC_TAG:
            if length > 8:  # values this long are stored by offset
                icc_span = (struct.unpack_from(en + "Q", entry, 12)[0], length)
            continue
        if tag == _TIFF_PHOTOSHOP_LAYERS_TAG:
            photoshop_span = (struct.unpack_from(en + "Q", entry, 12)[0], length)
            continue
        fmt = _BIGTIFF_VALUE_FMT.get(typ)
        if fmt is None:
            continue
        # A value of 8 bytes or fewer is stored inline in the value field.
        val = struct.unpack_from(en + fmt, entry, 12)[0]
        if tag == 0x0100:
            width = val
        elif tag == 0x0101:
            height = val
        elif tag == 0x0102:  # BitsPerSample, one SHORT per sample
            if length > 4:
                bits_offset = struct.unpack_from(en + "Q", entry, 12)[0]
            else:
                bits = val
        elif tag == 0x0106:
            photometric = val
        elif tag == 0x0115:
            samples = val
        elif tag == 0x0152:  # ExtraSamples: 1 / 2 = (un)associated alpha
            extra_alpha = length <= 4 and val in (1, 2)
    return _tiff_media_info(
        fp,
        en,
        width,
        height,
        samples,
        bits,
        bits_offset,
        photometric,
        extra_alpha,
        icc_span,
        photoshop_span,
    )


def _probe_tiff(fp: IO[bytes]) -> MediaInfo:
    bo = fp.read(2)
    if bo not in (b"II", b"MM"):
        raise ValueError(f"Not a valid TIFF file (bad byte order {bo!r})")
    en = "<" if bo == b"II" else ">"
    version = struct.unpack(en + "H", fp.read(2))[0]
    if version == 43:
        return _probe_bigtiff(fp, en)
    if version != 42:
        raise ValueError(f"Not a valid TIFF file (bad magic {version})")
    ifd_offset = struct.unpack(en + "I", fp.read(4))[0]
    fp.seek(ifd_offset)
    count = struct.unpack(en + "H", fp.read(2))[0]
    width = height = 0
    samples = bits = 1
    photometric = 2
    extra_alpha = False
    bits_offset: int | None = None
    icc_span: tuple[int, int] | None = None
    photoshop_span: tuple[int, int] | None = None
    for _ in range(count):
        entry = fp.read(12)
        tag, typ = struct.unpack(en + "HH", entry[:4])
        length = struct.unpack(en + "I", entry[4:8])[0]
        val = (
            struct.unpack(en + "H", entry[8:10])[0]
            if typ == 3
            else struct.unpack(en + "I", entry[8:12])[0]
        )
        if tag == 0x0100:
            width = val
        elif tag == 0x0101:
            height = val
        elif tag == 0x0102:  # BitsPerSample, one SHORT per sample
            if length > 2:
                bits_offset = struct.unpack(en + "I", entry[8:12])[0]
            else:
                bits = val
        elif tag == 0x0106:
            photometric = val
        elif tag == 0x0115:
            samples = val
        elif tag == 0x0152:  # ExtraSamples: 1 / 2 = (un)associated alpha
            extra_alpha = length <= 2 and val in (1, 2)
        elif tag == _TIFF_PHOTOSHOP_LAYERS_TAG:
            photoshop_span = (val, length)  # stored by offset (> 4 bytes)
        elif tag == _TIFF_ICC_TAG and length > 4:
            icc_span = (val, length)  # values this long are stored by offset
    return _tiff_media_info(
        fp,
        en,
        width,
        height,
        samples,
        bits,
        bits_offset,
        photometric,
        extra_alpha,
        icc_span,
        photoshop_span,
    )


# ---------------------------------------------------------------------------
# JPEG - SOF marker (still image, never alpha)
# ---------------------------------------------------------------------------


def _probe_jpeg(fp: IO[bytes]) -> MediaInfo:
    fp.read(2)  # SOI
    width = height = 0
    # An ICC profile too large for one segment is split over numbered APP2
    # chunks that have to be concatenated in order.
    icc_chunks: dict[int, bytes] = {}
    while True:
        b = fp.read(1)
        if not b:
            break
        if b != b"\xff":
            continue
        marker = fp.read(1)
        while marker == b"\xff":  # skip fill bytes
            marker = fp.read(1)
        m = marker[0]
        if m == 0xDA:  # start of scan: no metadata past here
            break
        # SOF0..SOF15 carry the frame size, except DHT(C4)/JPG(C8)/DAC(CC).
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            fp.read(3)  # length(2) + precision(1)
            height, width = struct.unpack(">HH", fp.read(4))
            continue
        length = struct.unpack(">H", fp.read(2))[0]
        if m == 0xE2:  # APP2, where an ICC profile lives
            body = fp.read(length - 2)
            if body.startswith(b"ICC_PROFILE\x00"):
                icc_chunks[body[12]] = body[14:]
            continue
        fp.seek(length - 2, 1)
    icc_profile = b"".join(icc_chunks[key] for key in sorted(icc_chunks)) or None
    return MediaInfo(
        width=width,
        height=height,
        has_alpha=False,
        icc_profile=icc_profile,
        depth=_color_depth(False, 8),
    )


# ---------------------------------------------------------------------------
# TGA - 18-byte header (still image)
# ---------------------------------------------------------------------------


def _probe_tga(fp: IO[bytes]) -> MediaInfo:
    header = fp.read(18)
    width, height = struct.unpack("<HH", header[12:16])
    image_type, bits_per_pixel = header[2], header[16]
    # AE treats only 32-bit TGA as having alpha (16-bit's single attribute
    # bit and 24-bit are reported as no-alpha). A colour-mapped image stays
    # indexed and a grayscale one gray (AE 2026; image types 9-11 are the
    # run-length encoded 1-3).
    has_alpha = bits_per_pixel == 32
    if image_type in (1, 9):
        depth = bits_per_pixel
    elif image_type in (3, 11):
        depth = _GRAY_DEPTHS.get(bits_per_pixel, 0)
    else:
        depth = _color_depth(has_alpha, 8)
    return MediaInfo(width=width, height=height, has_alpha=has_alpha, depth=depth)


# ---------------------------------------------------------------------------
# BMP - DIB header (still image)
# ---------------------------------------------------------------------------


def _probe_bmp(fp: IO[bytes]) -> MediaInfo:
    fp.read(14)  # BITMAPFILEHEADER
    dib_size = struct.unpack("<I", fp.read(4))[0]
    if dib_size == 12:
        # Legacy OS/2 BITMAPCOREHEADER stores width/height as u2.
        width, height = struct.unpack("<HH", fp.read(4))
    else:
        # BITMAPINFOHEADER (or later): width u4, height s4 (negative = top-down).
        width = struct.unpack("<I", fp.read(4))[0]
        height = abs(struct.unpack("<i", fp.read(4))[0])
    # AE allocates an alpha channel for BMP regardless of bit depth.
    return MediaInfo(
        width=width, height=height, has_alpha=True, depth=_color_depth(True, 8)
    )


# ---------------------------------------------------------------------------
# GIF - logical screen descriptor (still image; AE treats GIF as alpha)
# ---------------------------------------------------------------------------


def _skip_gif_sub_blocks(fp: IO[bytes]) -> None:
    """Seek past a chain of GIF data sub-blocks, up to its 0-length terminator."""
    while True:
        size = fp.read(1)
        if not size or size == b"\x00":
            return
        fp.seek(size[0], 1)


def _gif_frame_timing(fp: IO[bytes]) -> tuple[int, int]:
    """Return `(image count, summed delay in hundredths of a second)`.

    `fp` must be positioned after the logical screen descriptor and any global
    colour table. AE plays an animated GIF at the rate the Graphic Control
    Extension delays imply, so they decide both duration and frame rate.
    """
    frames = delay = 0
    while True:
        block = fp.read(1)
        if not block or block == b"\x3b":  # trailer
            return frames, delay
        if block == b"\x21":  # extension
            if fp.read(1) == b"\xf9":  # graphic control
                size = fp.read(1)
                if not size:
                    return frames, delay
                body = fp.read(size[0])
                if len(body) >= 3:
                    delay += struct.unpack_from("<H", body, 1)[0]
            _skip_gif_sub_blocks(fp)
        elif block == b"\x2c":  # image descriptor
            frames += 1
            fp.seek(8, 1)  # left, top, width, height
            packed = fp.read(1)
            if not packed:
                return frames, delay
            if packed[0] & 0x80:  # local colour table
                fp.seek(3 * (1 << ((packed[0] & 0x07) + 1)), 1)
            fp.read(1)  # LZW minimum code size
            _skip_gif_sub_blocks(fp)
        else:  # not a block introducer: the stream is not walkable
            return frames, delay


def _probe_gif(fp: IO[bytes]) -> MediaInfo:
    sig = fp.read(6)
    if sig[:3] != b"GIF" or sig[3:] not in (b"87a", b"89a"):
        raise ValueError("Not a valid GIF file (bad signature)")
    width, height = struct.unpack("<HH", fp.read(4))
    packed = fp.read(1)[0]
    fp.read(2)  # background colour index + pixel aspect ratio
    if packed & 0x80:  # global colour table
        fp.seek(3 * (1 << ((packed & 0x07) + 1)), 1)
    frames, delay = _gif_frame_timing(fp)
    depth = _color_depth(True, 8)  # AE reads every GIF as RGBA
    if frames < 2:  # a still
        return MediaInfo(width=width, height=height, has_alpha=True, depth=depth)
    if delay == 0:
        # Nothing in the file says how fast an all-zero-delay GIF should run.
        # AE stretches it to roughly two seconds, giving every frame the same
        # floor(200 / frames) hundredths - measured at 3, 5, 7, 9 and 14
        # frames. (ffmpeg instead substitutes a flat 10 hundredths.)
        delay = frames * max(1, 200 // frames)
    duration = delay / 100.0
    return MediaInfo(
        width=width,
        height=height,
        duration=duration,
        frame_rate=round(frames / duration, 3),
        has_alpha=True,
        depth=depth,
    )


# ---------------------------------------------------------------------------
# PSD / PSB - file header (still image)
# ---------------------------------------------------------------------------


# Additional-layer-info keys whose length field is 8 bytes (not 4) in PSB.
# `luni`/`lyid`/`lsct` and the adjustment keys are not among them.
PSB_8BYTE_KEYS = frozenset(
    {
        b"LMsk",
        b"Lr16",
        b"Lr32",
        b"Layr",
        b"Mt16",
        b"Mt32",
        b"Mtrn",
        b"Alph",
        b"FMsk",
        b"lnk2",
        b"FEid",
        b"FXid",
        b"PxSD",
        b"cinf",
    }
)

# Global additional-info blocks that hold the layer records when the classic
# Layer Info block is empty: 16/32-bit documents use Lr16/Lr32, and some
# writers use Layr.
_LAYER_RECORD_KEYS = (b"Lr16", b"Lr32", b"Layr")


def psd_layer_record_count(fp: IO[bytes], is_psb: bool) -> tuple[int, int]:
    """Walk a PSD/PSB stream to its layer records.

    `fp` must be positioned right after the 26-byte header. Skips the Color
    Mode Data and Image Resources sections and steps into the Layer and Mask
    Information section's nested Layer Info block. 16/32-bit documents keep
    that block empty and store the records inside a global `Lr16`/`Lr32`
    additional-info block instead; the walk continues there.

    Returns:
        `(record_count, remaining)` - the layer record count (`0` for a
        flattened document: an empty or truncated Layer-and-Mask or Layer
        Info section, and no `Lr16`/`Lr32`/`Layr` block) and the record
        bytes left after the count. On a non-zero count, `fp` is positioned
        at the first layer record.

    Shared by `_probe_psd` and `resolvers.psd_layers.read_psd_layers` so the
    two agree on which files count as flattened.
    """
    # Color Mode Data and Image Resources sections (4-byte lengths in both).
    fp.seek(struct.unpack(">I", fp.read(4))[0], 1)
    fp.seek(struct.unpack(">I", fp.read(4))[0], 1)
    # The section length and the nested layer-info length are 8 bytes in PSB,
    # 4 in PSD. The signed record count follows; a negative value flags
    # merged-transparency in the first alpha channel.
    len_fmt = ">Q" if is_psb else ">I"
    len_size = 8 if is_psb else 4
    raw = fp.read(len_size)
    if len(raw) < len_size or struct.unpack(len_fmt, raw)[0] == 0:
        return 0, 0
    section_end = fp.tell() + struct.unpack(len_fmt, raw)[0]
    layer_info_len = struct.unpack(len_fmt, fp.read(len_size))[0]
    if layer_info_len:
        return abs(struct.unpack(">h", fp.read(2))[0]), layer_info_len - 2
    # Empty Layer Info: walk the global additional-info blocks that follow
    # the Global Layer Mask Info for the record container block.
    glm_raw = fp.read(4)
    if len(glm_raw) < 4:
        return 0, 0
    fp.seek(struct.unpack(">I", glm_raw)[0], 1)
    while fp.tell() + 12 <= section_end:
        if fp.read(4) not in (b"8BIM", b"8B64"):
            break
        key = fp.read(4)
        if is_psb and key in PSB_8BYTE_KEYS:
            block_len = struct.unpack(">Q", fp.read(8))[0]
        else:
            block_len = struct.unpack(">I", fp.read(4))[0]
        if key in _LAYER_RECORD_KEYS:
            count_raw = fp.read(2)
            if len(count_raw) < 2:
                return 0, 0
            return abs(struct.unpack(">h", count_raw)[0]), block_len - 2
        # Global blocks are padded to a multiple of 4.
        fp.seek(block_len + (-block_len % 4), 1)
    return 0, 0


# Color-channel count per PSD color mode. A channel beyond the mode's
# color-channel count is alpha: 4 channels mean alpha for RGB but are all
# color for CMYK.
# Modes: 0 Bitmap, 1 Grayscale, 2 Indexed, 3 RGB, 4 CMYK, 8 Duotone, 9 Lab.
_PSD_BASE_CHANNELS = {0: 1, 1: 1, 2: 1, 3: 3, 4: 4, 8: 1, 9: 3}


def iter_image_resources(fp: IO[bytes]) -> Iterator[tuple[int, bytes]]:
    """Yield `(resource_id, body)` for each PSD image resource, in file order.

    `fp` must be positioned right after the 26-byte header (the walker skips
    the color-mode-data section itself); the position is NOT restored. A
    truncated or malformed section ends the iteration silently - callers keep
    their defaults for resources that never arrive.
    """
    try:
        fp.seek(struct.unpack(">I", fp.read(4))[0], 1)  # color mode data
        section = read_bounded(fp, struct.unpack(">I", fp.read(4))[0])
    except struct.error:
        return
    pos = 0
    while pos + 10 <= len(section):
        if section[pos : pos + 4] != b"8BIM":
            break
        resource_id = struct.unpack(">H", section[pos + 4 : pos + 6])[0]
        name_len = section[pos + 6]
        pos += 6 + ((name_len + 2) & ~1)
        if pos + 4 > len(section):
            break
        size = struct.unpack(">I", section[pos : pos + 4])[0]
        yield resource_id, section[pos + 4 : pos + 4 + size]
        pos += 4 + size + (size & 1)


def _psd_image_resources(fp: IO[bytes]) -> tuple[float, bytes | None]:
    """The document pixel aspect (resource 1064, 1.0 when absent) and the
    embedded ICC profile (resource 1039, `None` when absent).

    `fp` must be positioned right after the 26-byte header; the position is
    restored before returning. Photoshop stores the ratio as a truncated
    decimal (a user-typed 4/3 becomes 1.333); AE snaps it to the simple
    fraction when it imports (sspc 4/3, psd_layer_styles_single fixture),
    so the ratio is re-rationalized the same way here.
    """
    start = fp.tell()
    ratio = 1.0
    icc_profile = None
    for resource_id, body in iter_image_resources(fp):
        if resource_id == 1064 and len(body) >= 12:
            # u4 version + f8 ratio (x/y of a pixel).
            ratio = struct.unpack(">d", body[4:12])[0]
        elif resource_id == 1039:
            icc_profile = body
    fp.seek(start)
    # A corrupt resource can decode to NaN/inf, which Fraction() rejects.
    if ratio <= 0 or not math.isfinite(ratio):
        return 1.0, icc_profile
    return float(Fraction(ratio).limit_denominator(100)), icc_profile


def _probe_psd(fp: IO[bytes]) -> MediaInfo:
    if fp.read(4) != b"8BPS":
        raise ValueError("Not a valid PSD/PSB file (bad signature)")
    version = struct.unpack(">H", fp.read(2))[0]  # 1=PSD, 2=PSB
    fp.read(6)  # reserved
    channels = struct.unpack(">H", fp.read(2))[0]
    height, width = struct.unpack(">II", fp.read(8))
    bit_depth = struct.unpack(">H", fp.read(2))[0]
    color_mode = struct.unpack(">H", fp.read(2))[0]
    # The PSD/PSB specification bounds these header fields; anything else is
    # a corrupt file (and would not fit the `opti` bytes recording them).
    if (
        version not in (1, 2)
        or not 1 <= channels <= 56
        or bit_depth not in (1, 8, 16, 32)
        or color_mode not in (0, 1, 2, 3, 4, 7, 8, 9)
    ):
        raise ValueError(
            f"Not a valid PSD/PSB file (version {version}, {channels} channels, "
            f"{bit_depth} bits, colour mode {color_mode})"
        )
    pixel_aspect, icc_profile = _psd_image_resources(fp)
    layer_count, _ = psd_layer_record_count(fp, version == 2)
    # AE composites a layered PSD to RGBA (alpha from layer transparency)
    # unless its bottom layer is Photoshop's Background, which has no
    # transparency channel; a flattened document is opaque unless it carries
    # an alpha channel (AE 2026: psd_rgb8_bg_layer.psd imports opaque,
    # flattened_rgb_comp.aep writes alpha_mode 3 = no alpha).
    bottom_transparent = layer_count > 0 and _psd_record_has_transparency(
        fp, version == 2
    )
    base_channels = _PSD_BASE_CHANNELS.get(color_mode, 3)
    has_alpha = bottom_transparent or channels > base_channels
    # Without alpha a bitmap document has depth 0 and an indexed one stays
    # indexed, as for TIFF (AE 2026, photoshop_modes.aep).
    depth = _image_depth(
        has_alpha, bit_depth, gray=color_mode in (0, 1), indexed=color_mode == 2
    )
    return MediaInfo(
        width=width,
        height=height,
        has_alpha=has_alpha,
        bit_depth=bit_depth,
        layer_count=layer_count,
        color_mode=color_mode,
        # The alpha channel of a flattened document is not counted (AE 2026,
        # photoshop_modes.aep: psd_rgb8_flat_alpha.psd caches 3 channels).
        pixel_channels=base_channels + 1 if bottom_transparent else base_channels,
        pixel_aspect=pixel_aspect,
        icc_profile=icc_profile,
        depth=depth,
    )


def _psd_record_has_transparency(fp: IO[bytes], is_psb: bool) -> bool:
    """Whether the layer record at `fp` has a transparency channel (id -1)."""
    fp.seek(16, 1)  # the record's bounds
    count = struct.unpack(">H", fp.read(2))[0]
    entry = 2 + (8 if is_psb else 4)  # channel id + data length
    ids = fp.read(count * entry)
    return any(struct.unpack_from(">h", ids, i * entry)[0] == -1 for i in range(count))


def psd_layer_depth(info: MediaInfo, has_transparency: bool) -> int:
    """After Effects' depth for one layer of a layered PSD/PSB.

    A layer with transparency imports as RGBA at the document's bit depth;
    Photoshop's Background layer (no transparency) as the opaque document
    does (AE 2026: `psd_rgb8_bg_layer.psd` / `psd_rgb16_bg_layer.psd`).
    """
    if has_transparency:
        return _color_depth(True, info.bit_depth)
    if info.has_alpha:
        return _color_depth(False, info.bit_depth)
    return info.depth


def psd_layer_channels(info: MediaInfo, has_transparency: bool) -> int:
    """The channels After Effects counts for one raster layer of a layered
    PSD/PSB: the document's colour channels, plus one when the layer has
    transparency (AE 2026: a Background layer counts 3 channels, a gray
    layer 2)."""
    colour = _PSD_BASE_CHANNELS.get(info.color_mode, 3)
    return colour + (1 if has_transparency else 0)


def pixel_buffer_size(width: int, height: int, channels: int, bit_depth: int) -> int:
    """The decoded pixel buffer After Effects caches as the data size of a
    merged PSD/PSB, a TIFF still or one Photoshop layer:
    `width * height * channels * bytes per channel`."""
    return width * height * channels * (bit_depth // 8)


# ---------------------------------------------------------------------------
# MOV / QuickTime - atom tree (video and/or audio)
# ---------------------------------------------------------------------------


def _atoms(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield (type, body_start, atom_end) for each atom in [start, end)."""
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos : pos + 4], "big")
        atype = data[pos + 4 : pos + 8]
        body = pos + 8
        if size == 1:  # 64-bit extended size
            size = int.from_bytes(data[pos + 8 : pos + 16], "big")
            body = pos + 16
        elif size == 0:  # extends to end
            size = end - pos
        if size < 8 or pos + size > end:
            return
        yield atype, body, pos + size
        pos += size


def _u(data: bytes, off: int, n: int) -> int:
    return int.from_bytes(data[off : off + n], "big")


def _s(data: bytes, off: int, n: int) -> int:
    return int.from_bytes(data[off : off + n], "big", signed=True)


def _top_level_atoms(fp: IO[bytes], wanted: bytes) -> Iterator[bytes]:
    """Yield the body of each top-level atom of type `wanted`.

    Other bodies are seeked over, so the bulk of the file (`mdat`, often
    gigabytes) is never read into memory.
    """
    fp.seek(0, 2)
    file_end = fp.tell()
    fp.seek(0)
    pos = 0
    while pos + 8 <= file_end:
        header = fp.read(8)
        if len(header) < 8:
            return
        size = int.from_bytes(header[:4], "big")
        atype = header[4:8]
        body = pos + 8
        if size == 1:  # 64-bit extended size
            size = int.from_bytes(fp.read(8), "big")
            body = pos + 16
        elif size == 0:  # extends to end
            size = file_end - pos
        if size < 8 or pos + size > file_end:
            return
        if atype == wanted:
            yield fp.read(pos + size - body)
        pos += size
        fp.seek(pos)


def _read_moov(fp: IO[bytes]) -> bytes:
    """Return the body of the top-level `moov` atom, or `b""` if absent."""
    return next(_top_level_atoms(fp, b"moov"), b"")


def _tkhd_axes_swapped(data: bytes, end: int) -> bool:
    """Whether the `tkhd` display matrix turns the track a quarter turn.

    AE honours the matrix: a 640x360 track carrying a 90-degree rotation
    imports as 360x640. The 3x3 matrix sits immediately before the 16.16
    width/height pair, so it ends 8 bytes before the atom does (which holds
    for both `tkhd` versions). Only the a/b/c/d terms decide whether x maps
    onto y; a half turn leaves them on the diagonal and needs no swap.
    """
    matrix = end - 44
    if matrix < 0:
        return False
    a, b = _s(data, matrix, 4), _s(data, matrix + 4, 4)
    c, d = _s(data, matrix + 12, 4), _s(data, matrix + 16, 4)
    return abs(b) > abs(a) and abs(c) > abs(d)


def _stts_totals(data: bytes, body: int, end: int) -> tuple[int, int]:
    """Return `(sample_count, total_ticks)` summed over every `stts` run.

    AE follows these sums rather than the `mdhd` duration - a rotated fixture
    whose `mdhd` claimed one frame too many imported at the `stts` length.
    Reading only the first run also reports the wrong rate for variable frame
    rate media, where the runs alternate.
    """
    samples = ticks = 0
    for i in range(_u(data, body + 4, 4)):
        off = body + 8 + 8 * i
        if off + 8 > end:
            break
        count = _u(data, off, 4)
        samples += count
        ticks += count * _u(data, off + 4, 4)
    return samples, ticks


#: `tfhd` / `trun` flag bits naming the fields that are actually present.
_TFHD_BASE_OFFSET = 0x000001
_TFHD_SAMPLE_DESC = 0x000002
_TFHD_DEFAULT_DURATION = 0x000008
_TRUN_DATA_OFFSET = 0x000001
_TRUN_FIRST_SAMPLE_FLAGS = 0x000004
#: Per-sample `trun` fields, in the order they are stored.
_TRUN_SAMPLE_FIELDS = (0x000100, 0x000200, 0x000400, 0x000800)


def _fragment_totals(fp: IO[bytes], track_id: int) -> tuple[int, int]:
    """Return `(sample_count, total_ticks)` from one track's movie fragments.

    A fragmented file (an `empty_moov` stream) carries no `stts`; each sample's
    duration lives in its `traf`, either as the `tfhd` default or per sample in
    the `trun`. AE reads these, so a fragmented `.mp4` that py_aep reported as
    0 s / 0 fps imports in AE with its real duration and rate.
    """
    samples = ticks = 0
    for moof in _top_level_atoms(fp, b"moof"):
        for a1, b1, e1 in _atoms(moof, 0, len(moof)):
            if a1 != b"traf":
                continue
            default_duration = 0
            traf_track = -1
            for a2, b2, e2 in _atoms(moof, b1, e1):
                if a2 == b"tfhd":
                    flags = _u(moof, b2 + 1, 3)
                    traf_track = _u(moof, b2 + 4, 4)
                    off = b2 + 8
                    if flags & _TFHD_BASE_OFFSET:
                        off += 8
                    if flags & _TFHD_SAMPLE_DESC:
                        off += 4
                    if flags & _TFHD_DEFAULT_DURATION and off + 4 <= e2:
                        default_duration = _u(moof, off, 4)
                elif a2 == b"trun" and traf_track == track_id:
                    flags = _u(moof, b2 + 1, 3)
                    count = _u(moof, b2 + 4, 4)
                    samples += count
                    off = b2 + 8
                    if flags & _TRUN_DATA_OFFSET:
                        off += 4
                    if flags & _TRUN_FIRST_SAMPLE_FLAGS:
                        off += 4
                    row = 4 * sum(1 for f in _TRUN_SAMPLE_FIELDS if flags & f)
                    if flags & _TRUN_SAMPLE_FIELDS[0]:
                        for i in range(count):
                            if off + row * i + 4 > e2:
                                break
                            ticks += _u(moof, off + row * i, 4)
                    else:
                        ticks += count * default_duration
    return samples, ticks


def _probe_mov(fp: IO[bytes], undecodable: frozenset[bytes] = frozenset()) -> MediaInfo:
    """Probe a QuickTime-family container (`.mov`, `.m4v`, `.m4a`, `.mp4`).

    Args:
        fp: The open media file.
        undecodable: Video sample-entry codes whose track AE's importer
            cannot decode, so it must be reported as absent (see
            `_MP4_UNDECODABLE_CODECS`).
    """
    data = _read_moov(fp)
    width = height = 0
    duration = frame_rate = 0.0
    pixel_aspect = 1.0
    audio_sample_rate = 0.0
    has_audio = has_alpha = False
    video_bits = 8
    movie_ts = 0
    audio_elst_dur = 0.0

    for a2, b2, e2 in _atoms(data, 0, len(data)):
        if a2 == b"mvhd":
            v = data[b2]
            ts = _u(data, b2 + (20 if v == 1 else 12), 4)
            movie_ts = ts
            dur = _u(data, b2 + 24, 8) if v == 1 else _u(data, b2 + 16, 4)
            duration = dur / ts if ts else 0.0
        elif a2 == b"trak":
            handler = b""
            tw = th = 0
            track_id = 0
            swap_axes = False
            mts = mdur = 0
            samples = ticks = 0
            elst_seg_dur = 0
            elst_sentinel = 0xFFFFFFFF
            entry = _VideoSampleEntry()
            for a3, b3, e3 in _atoms(data, b2, e2):
                if a3 == b"tkhd":
                    v = data[b3]
                    track_id = _u(data, b3 + (20 if v == 1 else 12), 4)
                    tw = _u(data, e3 - 8, 4) >> 16
                    th = _u(data, e3 - 4, 4) >> 16
                    swap_axes = _tkhd_axes_swapped(data, e3)
                elif a3 == b"edts":
                    for ae, be, ee in _atoms(data, b3, e3):
                        if ae == b"elst" and ee - be >= 16:
                            # Entries follow version/flags(4) + entry_count(4);
                            # segment_duration is u32 (v0) or u64 (v1) in the
                            # movie timescale; the all-ones value is an empty edit.
                            ev = data[be]
                            elst_seg_dur = _u(data, be + 8, 8 if ev == 1 else 4)
                            elst_sentinel = (1 << (64 if ev == 1 else 32)) - 1
                elif a3 == b"mdia":
                    for a4, b4, e4 in _atoms(data, b3, e3):
                        if a4 == b"mdhd":
                            v = data[b4]
                            mts = _u(data, b4 + (20 if v == 1 else 12), 4)
                            mdur = (
                                _u(data, b4 + 24, 8) if v == 1 else _u(data, b4 + 16, 4)
                            )
                        elif a4 == b"hdlr":
                            handler = data[b4 + 8 : b4 + 12]
                        elif a4 == b"minf":
                            for a5, b5, e5 in _atoms(data, b4, e4):
                                if a5 != b"stbl":
                                    continue
                                for a6, b6, e6 in _atoms(data, b5, e5):
                                    if a6 == b"stsd":
                                        entry = _parse_stsd(data, b6, e6)
                                    elif a6 == b"stts" and e6 - b6 >= 16:
                                        samples, ticks = _stts_totals(data, b6, e6)
            if handler == b"vide" and entry.codec not in undecodable:
                # AE sizes footage by the stsd coded dimensions, not tkhd:
                # tkhd holds the *display* size (coded width x pixel aspect),
                # so trusting it counts an anamorphic file's aspect twice.
                width = entry.width or tw
                height = entry.height or th
                if swap_axes:
                    width, height = height, width
                # depth and pixel aspect are only meaningful for a visual
                # sample entry (reading them from an audio stsd gives garbage).
                if entry.depth == 32:
                    has_alpha = True
                video_bits = entry.bits_per_channel
                if entry.pixel_aspect:
                    # A quarter turn maps x onto y, so the sample aspect
                    # turns with the axes.
                    pixel_aspect = (
                        1 / entry.pixel_aspect if swap_axes else entry.pixel_aspect
                    )
                if not samples:  # fragmented: the durations live in the moofs
                    samples, ticks = _fragment_totals(fp, track_id)
                if mts and ticks:
                    frame_rate = round(mts * samples / ticks, 3)
                    duration = ticks / mts  # AE uses the video track's duration
                elif mts and mdur:
                    duration = mdur / mts
            elif handler == b"soun":
                has_audio = True
                # An audio track's media timescale is its sample rate.
                audio_sample_rate = float(mts)
                # AAC encoder pre-roll makes the mdhd/mvhd duration about one
                # edit-list media_time too long; the elst segment_duration (in
                # the movie timescale) is the playable length AE reports.
                if elst_seg_dur not in (0, elst_sentinel) and movie_ts:
                    audio_elst_dur = elst_seg_dur / movie_ts
    # For audio-only media (no video track sets width), prefer the edit-list
    # duration over the raw mdhd/mvhd duration.
    if width == 0 and audio_elst_dur:
        duration = audio_elst_dur
    return MediaInfo(
        width=width,
        height=height,
        duration=duration,
        frame_rate=frame_rate,
        has_alpha=has_alpha,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate,
        pixel_aspect=pixel_aspect,
        depth=_color_depth(has_alpha, video_bits) if width else 0,
    )


class _VideoSampleEntry(NamedTuple):
    """The fields a video `stsd` sample entry contributes to `MediaInfo`."""

    codec: bytes = b""
    width: int = 0
    height: int = 0
    depth: int = 0
    pixel_aspect: float = 0.0
    bits_per_channel: int = 8
    """The bits per channel AE decodes the codec at."""


#: Apple ProRes sample-entry codes. AE decodes ProRes at 16 bits per channel
#: (AE 2026 imports of its own ProRes 422 and 4444 renders).
_PRORES_CODECS = frozenset({b"apco", b"apcs", b"apcn", b"apch", b"ap4h", b"ap4x"})

#: H.264 profiles whose sequence parameter set carries the bit depth.
_AVC_HIGH_PROFILES = frozenset(
    {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}
)


def _avc_bit_depth(data: bytes, body: int, end: int) -> int:
    """Luma bit depth of the first sequence parameter set of an `avcC` box.

    AE decodes H.264 above 8 bits at 16 bits per channel (a High 10
    `mov_23_976.mov` caches depth 48, 8-bit High profile files 24).
    """
    if body + 8 > end or not data[body + 5] & 0x1F:
        return 8
    sps_end = min(body + 8 + _u(data, body + 6, 2), end)
    # Drop the NAL header byte and the emulation-prevention bytes.
    rbsp = data[body + 9 : sps_end].replace(b"\x00\x00\x03", b"\x00\x00")
    if len(rbsp) < 4 or rbsp[0] not in _AVC_HIGH_PROFILES:
        return 8
    bits = "".join(f"{byte:08b}" for byte in rbsp[3:16])
    _, pos = _exp_golomb(bits, 0)  # seq_parameter_set_id
    chroma_format, pos = _exp_golomb(bits, pos)
    if chroma_format == 3:  # 4:4:4 adds the separate-colour-plane flag
        pos += 1
    luma_minus8, _ = _exp_golomb(bits, pos)
    return 8 + luma_minus8


def _exp_golomb(bits: str, pos: int) -> tuple[int, int]:
    """Read one unsigned Exp-Golomb code from a bit string: `(value, end)`."""
    zeros = 0
    while pos + zeros < len(bits) and bits[pos + zeros] == "0":
        zeros += 1
    start = pos + zeros
    return int(bits[start : start + zeros + 1] or "1", 2) - 1, start + zeros + 1


def _parse_stsd(data: bytes, body: int, end: int) -> _VideoSampleEntry:
    """Decode the first sample description as a video sample entry."""
    entry = body + 8  # skip version/flags(4) + entry_count(4)
    if entry + 16 > end:
        return _VideoSampleEntry()
    entry_size = _u(data, entry, 4)
    codec = data[entry + 4 : entry + 8]
    # The visual sample entry is 86 bytes: a 16-byte base, then 16 bytes of
    # version/vendor/quality, then the coded width/height pair at +32.
    width = _u(data, entry + 32, 2) if entry + 36 <= end else 0
    height = _u(data, entry + 34, 2) if entry + 36 <= end else 0
    depth = _u(data, entry + 82, 2) if entry + 84 <= end else 0
    pixel_aspect = 0.0
    bits_per_channel = 16 if codec in _PRORES_CODECS else 8
    # Extension atoms (pasp, avcC) live after the 86-byte base video entry.
    for atype, b, e in _atoms(data, entry + 86, min(entry + entry_size, end)):
        if atype == b"pasp":
            h_spacing = _u(data, b, 4)
            v_spacing = _u(data, b + 4, 4)
            if v_spacing:
                # Unrounded: AE stores the exact ratio (4:3 -> 4/3).
                pixel_aspect = h_spacing / v_spacing
        elif atype == b"avcC" and _avc_bit_depth(data, b, e) > 8:
            bits_per_channel = 16
    return _VideoSampleEntry(
        codec, width, height, depth, pixel_aspect, bits_per_channel
    )


#: Video sample-entry codes AE 2026's Media Core `.mp4` importer cannot
#: decode. AE drops such a track and imports whatever is left, so an `.aep`
#: that claims the real video track instead makes AE report the footage
#: MISSING on open - the track must be reported as absent. Codecs are listed
#: only once verified, since under-claiming a codec AE *can* decode breaks
#: the footage too (AE warns and renders nothing).
_MP4_UNDECODABLE_CODECS = frozenset({b"vp09", b"av01"})


def _probe_mp4(fp: IO[bytes]) -> MediaInfo:
    """Probe an `.mp4`.

    MP4 shares the QuickTime atom tree, but AE routes `.mp4` through its
    Media Core importer, which decodes fewer video codecs than the
    QuickTime importer used for `.mov`/`.m4v`.

    Raises:
        ValueError: If the file has no track AE can decode. AE refuses such a
            file outright ("The source compression type is not supported"),
            so there is no import for py-aep to reproduce.

    Whether AE refuses depends on what survives dropping the undecodable
    video, not on which codec it was. All four cells were measured in AE
    2026; the two kept fixtures cover one codec and one outcome each:

    | video | audio | AE 2026            | fixture                   |
    |-------|-------|--------------------|---------------------------|
    | av01  | AAC   | imports audio only | `mp4_av1_with_audio.mp4`  |
    | vp09  | none  | refused            | `mp4_vp9_no_audio.mp4`    |
    | vp09  | AAC   | imports audio only | (measured, file not kept) |
    | av01  | none  | refused            | (measured, file not kept) |
    """
    info = _probe_mov(fp, undecodable=_MP4_UNDECODABLE_CODECS)
    if info.width or info.has_audio:
        return info
    # Nothing survived. Re-probe ungated to tell an undecodable codec (AE
    # refuses the file) from a file whose atom tree we simply could not read,
    # so the error names the right problem.
    if _probe_mov(fp).width == 0:
        raise ValueError(
            "Could not read a video or audio track from this .mp4 (no "
            "readable moov atom)."
        )
    raise ValueError(
        "After Effects cannot import this .mp4: it has no video track in "
        "a codec AE decodes, and no audio track either. AE refuses the "
        'file with "The source compression type is not supported".'
    )


# ---------------------------------------------------------------------------
# FBX - 3D scene (AE renders at fixed defaults; dims are not in the file)
# ---------------------------------------------------------------------------

_FBX_MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"


def _probe_fbx(fp: IO[bytes]) -> MediaInfo:
    if fp.read(len(_FBX_MAGIC)) != _FBX_MAGIC:
        raise ValueError("Not a binary FBX file (bad magic)")
    # AE imports an FBX as a 1920x1080, 30 fps, 30 s 3D scene regardless of the
    # scene's authored render settings, and re-reads the geometry on open.
    return MediaInfo(
        width=1920,
        height=1080,
        duration=30.0,
        frame_rate=30.0,
        has_alpha=True,
        depth=_color_depth(True, 8),
    )


# ---------------------------------------------------------------------------
# Data footage (txt/csv/json) - AE imports as a 0x0 data item
# ---------------------------------------------------------------------------


def _probe_data(fp: IO[bytes]) -> MediaInfo:
    """Text/CSV/JSON data footage: no dimensions, duration, or audio."""
    return MediaInfo()


# ---------------------------------------------------------------------------
# mgjson - After Effects motion-graphics data stream (duration from samples)
# ---------------------------------------------------------------------------


def _parse_mgjson_time(t: str) -> datetime | None:
    """Parse an mgjson ISO-8601 sample time, tolerating fractional-second
    precision and timezone offsets that Python 3.7's strict
    `datetime.fromisoformat` rejects.

    Returns a naive `datetime` (any timezone offset is dropped - all samples
    in a stream share one offset, so the inter-sample span is unaffected) or
    `None` if the value cannot be parsed.
    """
    s = t.strip()
    # Drop a trailing 'Z' or numeric UTC offset (+HH:MM / +HHMM); the span
    # between samples is offset-independent.
    s = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", s)
    # Clamp over-long fractional seconds to 6 digits (strptime %f accepts 1-6).
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _probe_mgjson(fp: IO[bytes]) -> MediaInfo:
    doc = json.load(fp)
    times = []
    for stream in doc.get("dataDynamicSamples", []):
        for sample in stream.get("samples", []):
            t = sample.get("time")
            if t:
                parsed = _parse_mgjson_time(t)
                if parsed is not None:
                    times.append(parsed)
    if not times:
        return MediaInfo(frame_rate=30.0)
    span = (max(times) - min(times)).total_seconds()
    # AE imports mgjson at a fixed 30 fps and reports the span plus one frame.
    return MediaInfo(duration=span + 1.0 / 30.0, frame_rate=30.0)


# ---------------------------------------------------------------------------
# MP3 - MPEG audio frame header (audio only)
# ---------------------------------------------------------------------------

_MP3_SR = {
    3: (44100, 48000, 32000),
    2: (22050, 24000, 16000),
    0: (11025, 12000, 8000),
}
_MP3_BR_M1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BR_M2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)


def _skip_id3v2(raw: bytes) -> int:
    """Byte offset of the audio data after a leading ID3v2 tag (0 if absent).

    The tag length is a 28-bit syncsafe integer in header bytes 6-9, and it
    covers neither the 10-byte header nor the optional 10-byte ID3v2.4 footer
    that flag bit 4 announces.
    """
    if raw[:3] == b"ID3" and len(raw) >= 10:
        s = raw[6:10]
        size = (
            (s[0] & 0x7F) << 21
            | (s[1] & 0x7F) << 14
            | (s[2] & 0x7F) << 7
            | (s[3] & 0x7F)
        )
        return 10 + size + (10 if raw[5] & 0x10 else 0)
    return 0


def _mp3_frame_size(header: int) -> int:
    """Length in bytes of the Layer III frame `header` describes (0 if bogus).

    The frame-size coefficient is samples-per-frame/8 (1152/8=144 for MPEG-1,
    576/8=72 for MPEG-2/2.5).
    """
    version = (header >> 19) & 0x3  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    layer = (header >> 17) & 0x3  # 1 = Layer III
    bitrate_i = (header >> 12) & 0xF
    sr_i = (header >> 10) & 0x3
    if version == 1 or layer != 1 or bitrate_i in (0, 0xF) or sr_i == 3:
        return 0
    bitrate = (_MP3_BR_M1_L3 if version == 3 else _MP3_BR_M2_L3)[bitrate_i] * 1000
    spf = 1152 if version == 3 else 576
    return spf // 8 * bitrate // _MP3_SR[version][sr_i] + ((header >> 9) & 0x1)


def _find_mp3_frame(window: bytes) -> int:
    """Offset of the first MPEG audio frame in `window`, or -1 if none syncs.

    A well-formed file starts its audio exactly where the tag ended, so offset
    0 is taken on its own. Past that the search needs corroboration: a
    candidate counts only when the frame its own length points at also syncs,
    which rejects a stray 0xFF pair inside tag or junk bytes. Scanning at all
    is what keeps a footer-bearing or sloppily tagged file - where the audio
    does not begin at the tag boundary - from reporting a zero duration.
    """
    n = len(window)
    if (
        n >= 4
        and window[0] == 0xFF
        and window[1] & 0xE0 == 0xE0
        and _mp3_frame_size(struct.unpack_from(">I", window, 0)[0])
    ):
        return 0
    pos = 1
    while pos + 4 <= n:
        if window[pos] == 0xFF and window[pos + 1] & 0xE0 == 0xE0:
            size = _mp3_frame_size(struct.unpack_from(">I", window, pos)[0])
            nxt = pos + size
            if size and (
                nxt + 2 > n  # this frame runs to the end of the window
                or (window[nxt] == 0xFF and window[nxt + 1] & 0xE0 == 0xE0)
            ):
                return pos
        pos += 1
    return -1


def _probe_mp3(fp: IO[bytes]) -> MediaInfo:
    # The duration math needs only the file size, the first frame header and
    # the fixed-offset Xing/Info tag - never the audio payload, so read a
    # bounded window instead of the whole file.
    audio_start = _skip_id3v2(fp.read(10))
    fp.seek(0, 2)
    file_size = fp.tell()
    fp.seek(audio_start)
    # A 64 KiB window holds several max-size frames, so only a pathological
    # amount of leading garbage escapes the search.
    window = fp.read(65536)
    offset = _find_mp3_frame(window)
    if offset < 0:
        return MediaInfo(has_audio=True)
    audio_start += offset
    # Frame header (4) + max side info (32) + a Xing or VBRI tag; VBRI's frame
    # count is the furthest field, ending 54 bytes into the frame.
    raw = window[offset : offset + 64]
    h = struct.unpack_from(">I", raw, 0)[0]
    mpeg_ver = (h >> 19) & 0x3  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    sr_i = (h >> 10) & 0x3
    mono = ((h >> 6) & 0x3) == 3
    sr = _MP3_SR.get(mpeg_ver, (0, 0, 0))[sr_i] if sr_i < 3 else 0
    spf = 1152 if mpeg_ver == 3 else 576
    # A Xing/Info header (VBR) carries the exact frame count; else assume CBR.
    side = (17 if mono else 32) if mpeg_ver == 3 else (9 if mono else 17)
    duration = 0.0
    tag_at = 4 + side
    if raw[tag_at : tag_at + 4] in (b"Xing", b"Info"):
        flags = struct.unpack_from(">I", raw, tag_at + 4)[0]
        if flags & 0x1 and sr:
            frames = struct.unpack_from(">I", raw, tag_at + 8)[0]
            duration = frames * spf / sr
    elif raw[36:40] == b"VBRI" and sr and len(raw) >= 54:
        # Fraunhofer's VBR tag sits at a fixed offset (frame start + 4 + 32)
        # rather than after the side info: tag(4) version(2) delay(2)
        # quality(2) bytes(4) frames(4). AE ignores it and falls back to a
        # bitrate estimate that is wrong for a variable-rate file (4.91 s for
        # an 8.05 s fixture), so this reports the true length instead.
        if struct.unpack_from(">H", raw, 40)[0] == 1:  # tag version
            frames = struct.unpack_from(">I", raw, 50)[0]
            duration = frames * spf / sr
    elif sr:
        # _find_mp3_frame already rejected the reserved bitrate/rate codes, so
        # the frame size here is always > 0.
        frame_size = _mp3_frame_size(h)
        duration = (file_size - audio_start) // frame_size * spf / sr
    return MediaInfo(duration=duration, has_audio=True, audio_sample_rate=float(sr))


# ---------------------------------------------------------------------------
# AAC - ADTS frame stream (audio only)
# ---------------------------------------------------------------------------

# ADTS sampling-frequency index -> Hz (indices 13-15 are reserved/explicit).
_AAC_SR = (
    96000,
    88200,
    64000,
    48000,
    44100,
    32000,
    24000,
    22050,
    16000,
    12000,
    11025,
    8000,
    7350,
)


def _adts_frame_len(raw: bytes, pos: int) -> int:
    """13-bit ADTS frame length: low 2 bits of byte 3, all of byte 4, high 3
    bits of byte 5."""
    return (raw[pos + 3] & 0x03) << 11 | raw[pos + 4] << 3 | raw[pos + 5] >> 5


def _is_adts_header(raw: bytes, pos: int, n: int) -> bool:
    """Whether `pos` begins a plausible ADTS frame header.

    Beyond the 12-bit sync word this checks the layer bits (always 0 for ADTS)
    and the sampling-frequency index (< 13), and that the frame length is at
    least a full header - enough to reject a coincidental `0xFF 0xFx` byte pair
    in non-ADTS data.
    """
    return (
        pos + 7 <= n
        and raw[pos] == 0xFF
        and raw[pos + 1] & 0xF0 == 0xF0
        and (raw[pos + 1] >> 1) & 0x3 == 0
        and (raw[pos + 2] >> 2) & 0xF < 13
        and _adts_frame_len(raw, pos) >= 7
    )


def _probe_aac(fp: IO[bytes]) -> MediaInfo:
    """AAC in a raw ADTS stream (audio only).

    Each ADTS frame carries 1024 samples per raw-data-block; the duration is
    the summed sample count divided by the sampling rate. After Effects
    decodes the file via Windows Media Foundation and may report a slightly
    different duration (decoder priming), but it re-derives the value from
    the located file on open, so the header estimate never affects playback.
    """
    audio_start = _skip_id3v2(fp.read(10))
    fp.seek(0, 2)
    file_size = fp.tell()
    fp.seek(audio_start)
    # Locate the first real ADTS frame: a valid header whose successor also
    # syncs (or which ends the file). Requiring the next frame guards against
    # locking onto a coincidental sync word in leading non-ADTS bytes. A
    # 64 KiB window holds several max-size (8191-byte) frames, so only a
    # pathological amount of leading garbage escapes it.
    window = fp.read(65536)
    n = len(window)
    pos = 0
    while pos + 7 <= n:
        if _is_adts_header(window, pos, n):
            nxt = pos + _adts_frame_len(window, pos)
            if audio_start + nxt >= file_size or _is_adts_header(window, nxt, n):
                break
        pos += 1
    else:
        return MediaInfo(has_audio=True)
    sr_i = (window[pos + 2] >> 2) & 0xF
    sr = _AAC_SR[sr_i] if sr_i < len(_AAC_SR) else 0
    # Walk the stream header-to-header, seeking over the audio payloads so
    # the file is never loaded whole.
    total_samples = 0
    fp.seek(audio_start + pos)
    while True:
        hdr = fp.read(7)
        if len(hdr) < 7 or hdr[0] != 0xFF or hdr[1] & 0xF0 != 0xF0:
            break
        frame_len = _adts_frame_len(hdr, 0)
        if frame_len < 7:  # shorter than the header: corrupt, stop scanning
            break
        total_samples += 1024 * ((hdr[6] & 0x03) + 1)
        fp.seek(frame_len - 7, 1)
    duration = total_samples / sr if sr else 0.0
    return MediaInfo(duration=duration, has_audio=True, audio_sample_rate=float(sr))


# ---------------------------------------------------------------------------
# SWF - file header (AE rasterizes the movie to video)
# ---------------------------------------------------------------------------


def _probe_swf(fp: IO[bytes]) -> MediaInfo:
    sig = fp.read(3)
    fp.read(5)  # version (1 byte) + file length (LE u32)
    if sig == b"FWS":
        body = fp.read(21)
    elif sig == b"CWS":
        body = zlib.decompress(fp.read())[:21]
    elif sig == b"ZWS":
        fp.read(4)  # uncompressed length precedes the LZMA stream
        stream = fp.read()
        # A SWF LZMA body is 5 props bytes then the raw stream, with no 8-byte
        # uncompressed-size field; splice one in (unknown = all ones) so the
        # FORMAT_ALONE decoder accepts it.
        body = lzma.decompress(
            stream[:5] + b"\xff" * 8 + stream[5:], format=lzma.FORMAT_ALONE
        )[:21]
    else:
        raise ValueError("Not a valid SWF file (bad signature)")
    # Frame size is a bit-packed RECT (twips): nbits in the top 5 bits, then
    # four nbits-wide fields (xmin, xmax, ymin, ymax). The stage is non-negative.
    nbits = body[0] >> 3
    rect_bytes = (5 + 4 * nbits + 7) // 8
    bits = "".join(format(b, "08b") for b in body[:rect_bytes])
    vals = []
    pos = 5
    for _ in range(4):
        vals.append(int(bits[pos : pos + nbits], 2))
        pos += nbits
    width = (vals[1] - vals[0]) // 20
    height = (vals[3] - vals[2]) // 20
    fr_raw = struct.unpack_from("<H", body, rect_bytes)[0]
    frame_rate = fr_raw / 256.0  # 8.8 fixed-point
    frame_count = struct.unpack_from("<H", body, rect_bytes + 2)[0]
    duration = frame_count / frame_rate if frame_rate else 0.0
    return MediaInfo(
        width=width,
        height=height,
        duration=duration,
        frame_rate=frame_rate,
        has_alpha=True,
        depth=_color_depth(True, 8),
    )


# ---------------------------------------------------------------------------
# MPEG-1 system / MPEG-2 program stream - pack headers, PES, then the MPEG-2
# decoder shared with the transport-stream probe (AE 2026 import)
# ---------------------------------------------------------------------------

#: MPEG-2 `frame_rate_code` -> the 3-decimal rate AE stores. A
#: `frame_rate_extension` scales this rounded rate, not the exact one: AE
#: 2026 stores 7.492 (29.97 / 4) for an extension denominator of 3.
_MPEG2_RATES = {
    1: 23.976,
    2: 24.0,
    3: 25.0,
    4: 29.97,
    5: 30.0,
    6: 50.0,
    7: 59.94,
    8: 60.0,
}
#: The pixel aspects an MPEG-1 system stream keeps as a fraction: square
#: pixels, the D1/DV presets and the HDV 4/3. AE stores any other one rounded
#: to 4 decimals over 10000 (704x576 4:3 -> 10909/10000, where a transport
#: stream stores 12/11; AE 2026).
_MPEG1_ASPECTS = frozenset(
    {(1, 1), (10, 11), (40, 33), (768, 702), (1024, 702), (4, 3)}
)


def _pes_payload_start(data: bytes, pos: int, end: int) -> int:
    """Offset of a PES packet's payload, skipping its variable-length header."""
    p = pos + 6
    if p < end and data[p] & 0xC0 == 0x80:  # MPEG-2 PES: flags(2) + header len
        return min(p + 3 + (data[p + 2] if p + 3 <= end else 0), end)
    while p < end and data[p] == 0xFF:  # MPEG-1 PES: stuffing bytes
        p += 1
    if p + 1 < end and data[p] & 0xC0 == 0x40:  # STD buffer scale/size
        p += 2
    if p < end:
        if data[p] & 0xF0 == 0x20:  # PTS only
            p += 5
        elif data[p] & 0xF0 == 0x30:  # PTS + DTS
            p += 10
        elif data[p] == 0x0F:  # neither
            p += 1
    return min(p, end)


class _ProgramStream(NamedTuple):
    video: bytes
    """The video elementary stream."""
    audio: bytes
    """The first audio PES payload (an MPEG audio or AC-3 frame starts it)."""
    audio_kind: str
    """`"mpa"`, `"ac3"`, `"private"` for another private stream 1 payload,
    `""` without audio."""
    mpeg1: bool
    """An MPEG-1 system stream rather than an MPEG-2 program stream: AE 2026
    imports the two through different rules (see `_probe_mpeg`)."""


def _program_stream(data: bytes) -> _ProgramStream:
    """Demultiplex a program stream.

    The video elementary stream has to be reassembled before its start codes
    can be read: a start code routinely straddles a PES packet boundary, so
    scanning the muxed file both misses real pictures and matches the zero
    padding that precedes a pack or PES header. Counting the raw file was off
    by one in both directions on the measured fixtures.
    """
    out = bytearray()
    audio = b""
    audio_kind = ""
    mpeg1 = False
    pos, n = 0, len(data)
    while pos + 4 <= n:
        if data[pos : pos + 3] != b"\x00\x00\x01":
            pos += 1
            continue
        stream_id = data[pos + 3]
        if stream_id == 0xBA:  # pack header
            if pos + 5 > n:
                break
            if data[pos + 4] & 0xC0 == 0x40:  # MPEG-2: 14 bytes + stuffing
                if pos + 14 > n:
                    break
                pos += 14 + (data[pos + 13] & 0x07)
            else:  # MPEG-1: a flat 12 bytes
                mpeg1 = True
                pos += 12
            continue
        if stream_id == 0xB9:  # program end
            break
        if pos + 6 > n:
            break
        length = int.from_bytes(data[pos + 4 : pos + 6], "big")
        end = min(pos + 6 + length, n) if length else n
        payload = _pes_payload_start(data, pos, end)
        if 0xC0 <= stream_id <= 0xDF:  # MPEG audio
            if not audio_kind:
                audio, audio_kind = data[payload:end], "mpa"
        elif stream_id == 0xBD:  # private stream 1: AC-3 behind a 4-byte header
            if not audio_kind:
                if payload < end and 0x80 <= data[payload] <= 0x87:
                    audio, audio_kind = data[payload + 4 : end], "ac3"
                else:
                    audio_kind = "private"
        elif 0xE0 <= stream_id <= 0xEF:
            out += data[payload:end]
        pos = end
    return _ProgramStream(bytes(out), audio, audio_kind, mpeg1)


def _probe_mpeg(fp: IO[bytes]) -> MediaInfo:
    """Probe an MPEG-1 system stream or MPEG-2 program stream the way After
    Effects 2026 imports it.

    Neither carries a duration, so every picture is counted (the whole file
    is read). The sequence header gives the size, rate and aspect through
    the MPEG-2 decoder shared with the transport-stream probe
    (`_mpeg2_sequence`); unlike a transport stream, a program stream keeps an
    open GOP's leading B pictures, and AE refuses one that does not open with
    a sequence header. An MPEG-1 system stream goes through a different AE
    path: fields follow the size rules of `_default_field_order`, a
    non-preset pixel aspect is rounded to 4 decimals, the first GOP time code
    becomes the start timecode, and a frame-rate extension denominator is
    refused.

    Raises:
        ValueError: If the file has no video, does not start with a sequence
            header, states no frame rate, or (MPEG-1 system streams) divides
            its rate through a frame-rate extension - all refused by AE.
    """
    stream = _program_stream(fp.read())
    video = stream.video
    first = video.find(b"\x00\x00\x01")
    if first < 0 or video[first + 3] != 0xB3:
        raise ValueError(
            "After Effects cannot open an MPEG program stream that does not "
            "start with a sequence header"
        )
    sequence = _mpeg2_sequence(video)
    fps = round(sequence.fps, 3)
    if not fps:
        raise ValueError("The MPEG video stream states no frame rate")
    if stream.mpeg1 and sequence.rate_divisor > 1:
        raise ValueError(
            "After Effects cannot open an MPEG-1 system stream whose frame "
            "rate extension divides the rate"
        )
    width, height = sequence.width, sequence.height
    frames = video.count(b"\x00\x00\x01\x00")
    has_audio = bool(stream.audio_kind)
    sample_rate, channels = (
        _audio_format(stream.audio_kind, stream.audio) if has_audio else (0.0, 0)
    )
    timecode_start, drop_frame = 0, True
    if stream.mpeg1:
        terms = _mpeg1_pixel_aspect(sequence.aspect_code, width, height)
        if sequence.interlaced:
            field_order = 1
        else:
            field_order = _default_field_order(width, height, fps)
        labelled = field_order != 0
        timecode_start, drop_frame = _mpeg2_gop_timecode(video, fps)
    else:
        terms = _mpeg2_pixel_aspect(sequence.aspect_code, width, height)
        field_order = 1 if sequence.interlaced else 0
        labelled = _mpeg2_field_label(sequence.interlaced, stream.audio_kind, channels)
    return MediaInfo(
        width=width,
        height=height,
        duration=frames / fps,
        frames=frames,
        frame_rate=fps,
        has_audio=has_audio,
        audio_sample_rate=sample_rate,
        pixel_aspect=terms[0] / terms[1],
        depth=_color_depth(False, 8),
        audio_channels=channels,
        field_order=field_order,
        field_label=labelled,
        timecode_start=timecode_start,
        timecode_drop_frame=drop_frame,
        pixel_aspect_terms=terms,
    )


# ---------------------------------------------------------------------------
# Radiance HDR (RGBE) - text header with a resolution line (still image)
# ---------------------------------------------------------------------------


def _probe_hdr(fp: IO[bytes]) -> MediaInfo:
    if not fp.readline().startswith(b"#?"):
        raise ValueError("Not a Radiance HDR file (missing '#?' identifier)")
    while True:
        line = fp.readline()
        if not line:
            raise ValueError("Unexpected EOF in Radiance HDR header")
        if line.strip() == b"":  # blank line separates header from resolution
            break
    # Resolution line is two axis specifiers, e.g. "-Y 426 +X 640"; the X
    # specifier gives width and the Y specifier gives height. Radiance allows
    # either order (and either sign), so key off the axis letter, not position.
    parts = fp.readline().split()
    if len(parts) < 4:
        raise ValueError("Cannot parse HDR resolution line")
    dims = {parts[0][-1:]: int(parts[1]), parts[2][-1:]: int(parts[3])}
    if b"X" not in dims or b"Y" not in dims:
        raise ValueError("Cannot parse HDR resolution line (missing X or Y axis)")
    # Radiance RGBE is floating-point RGB.
    return MediaInfo(width=dims[b"X"], height=dims[b"Y"], depth=_color_depth(False, 32))


# ---------------------------------------------------------------------------
# Canon CRW (CIFF) - Camera Raw still
# ---------------------------------------------------------------------------

_CIFF_IMAGE_INFO = 0x1810


def _probe_crw(fp: IO[bytes]) -> MediaInfo:
    data = fp.read()
    order = {b"II": "<", b"MM": ">"}.get(data[:2])
    if order is None or data[6:14] != b"HEAPCCDR":
        raise ValueError("Not a Canon CRW file (missing CIFF heap header)")
    (header_length,) = struct.unpack(order + "I", data[2:6])
    info = _ciff_record(data, order, header_length, len(data), _CIFF_IMAGE_INFO)
    if info is None:
        raise ValueError("CRW file has no ImageInfo record")
    # Camera Raw develops the image at the ImageInfo size, turned by its
    # rotation (AE 2026 reports a CRW marked 90 or 270 degrees upright).
    width, height, _pixel_aspect, rotation = struct.unpack(order + "IIfi", info[:16])
    if rotation % 180 == 90:
        width, height = height, width
    # AE 2026 caches a developed raw as 16-bit RGB (crw.crw: depth 48).
    return MediaInfo(width=width, height=height, depth=_color_depth(False, 16))


def _ciff_record(
    data: bytes, order: str, start: int, end: int, wanted: int
) -> bytes | None:
    """The body of the first `wanted` record in the CIFF heap `[start, end)`."""
    (table,) = struct.unpack(order + "I", data[end - 4 : end])
    table += start
    (count,) = struct.unpack(order + "H", data[table : table + 2])
    for i in range(count):
        entry = table + 2 + i * 10
        tag, size, offset = struct.unpack(order + "HII", data[entry : entry + 10])
        if tag & 0xC000:  # value stored in the entry itself: not a heap
            continue
        body = start + offset
        if tag & 0x3800 in (0x2800, 0x3000):  # a sub-heap
            if size >= end - start:
                # A sub-heap lies inside its parent; one that does not would
                # recurse forever on a malformed file.
                raise ValueError("CRW file has a malformed CIFF heap")
            found = _ciff_record(data, order, body, body + size, wanted)
            if found is not None:
                return found
        elif tag & 0x3FFF == wanted:
            return data[body : body + size]
    return None


# ---------------------------------------------------------------------------
# AI / EPS / PDF - vector page dimensions (still image, TEXT source format)
# ---------------------------------------------------------------------------

_MEDIABOX_RE = re.compile(
    rb"/MediaBox\s*\[\s*([\d.+-]+)\s+([\d.+-]+)\s+([\d.+-]+)\s+([\d.+-]+)\s*\]"
)


#: AE 2026 caches AI/EPS/PDF footage, and each of its layers, as 8-bit RGBA.
_VECTOR_DEPTH = _color_depth(True, 8)


def _probe_pdf(fp: IO[bytes]) -> MediaInfo:
    m = _MEDIABOX_RE.search(fp.read())
    if m is None:
        return MediaInfo(has_alpha=True, depth=_VECTOR_DEPTH)
    x0, y0, x1, y1 = (float(g) for g in m.groups())
    return MediaInfo(
        width=round(x1 - x0),
        height=round(y1 - y0),
        has_alpha=True,
        depth=_VECTOR_DEPTH,
    )


def _probe_eps(fp: IO[bytes]) -> MediaInfo:
    width = height = 0
    hires = False
    for raw in fp:
        line = raw.strip()
        if line.startswith(b"%%HiResBoundingBox:"):
            nums = line.split(b":", 1)[1].split()
            if len(nums) >= 4:
                llx, lly, urx, ury = (float(n) for n in nums[:4])
                width, height = round(urx - llx), round(ury - lly)
                hires = True
        elif not hires and line.startswith(b"%%BoundingBox:"):
            rest = line.split(b":", 1)[1].strip()
            if rest != b"(atend)":
                nums = rest.split()
                if len(nums) >= 4:
                    llx, lly, urx, ury = (float(n) for n in nums[:4])
                    width, height = round(urx - llx), round(ury - lly)
        elif line.startswith(b"%%EndComments"):
            break
    return MediaInfo(width=width, height=height, has_alpha=True, depth=_VECTOR_DEPTH)


def _probe_text(fp: IO[bytes]) -> MediaInfo:
    """AI/EPS/PDF dimensions: PDF uses /MediaBox, EPS/PostScript %%BoundingBox."""
    sig = fp.read(4)
    fp.seek(0)
    if sig == b"%PDF":
        return _probe_pdf(fp)
    return _probe_eps(fp)


# ---------------------------------------------------------------------------
# WMV / ASF - header objects (dims exact; duration/fps are decoder-derived)
# ---------------------------------------------------------------------------

_ASF_HEADER = bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C")
_ASF_FILE_PROPS = bytes.fromhex("A1DCAB8C47A9CF118EE400C00C205365")
_ASF_STREAM_PROPS = bytes.fromhex("9107DCB7B7A9CF118EE600C00C205365")
_ASF_HEADER_EXTENSION = bytes.fromhex("B503BF5F2EA9CF118EE300C00C205365")
_ASF_EXT_STREAM_PROPS = bytes.fromhex("CBA5E61472C632438399A96952065B5A")
_ASF_METADATA = bytes.fromhex("EACBF8C5AF5B77488467AA8C44FA4CCA")
_ASF_VIDEO_PREFIX = bytes.fromhex("C0EF19BC")  # first 4 LE bytes of the video GUID
_ASF_AUDIO_PREFIX = bytes.fromhex("409E69F8")  # first 4 LE bytes of the audio GUID


def _asf_objects(body: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield `(guid, payload_start, payload_end)` for each ASF header object.

    Descends into the Header Extension Object, which AE reads: the stream's
    frame rate and pixel aspect live in objects nested inside it, invisible to
    a walk that only steps over the top-level objects. Its nested objects begin
    46 bytes in - object GUID(16) + size(8) + a reserved GUID(16) + a reserved
    u2 + the extension data size u4.
    """
    pos = start
    while pos + 24 <= end:
        guid = body[pos : pos + 16]
        size = struct.unpack_from("<Q", body, pos + 16)[0]
        if size < 24 or pos + size > end:
            return
        yield guid, pos + 24, pos + size
        if guid == _ASF_HEADER_EXTENSION:
            yield from _asf_objects(body, pos + 46, pos + size)
        pos += size


#: Metadata Object value types that carry an integer, and their struct codes.
#: BOOL is 16-bit here (only the Extended Content Description Object widens
#: it to 32), so 2 and 5 share a code.
_ASF_INT_TYPES = {2: "<H", 3: "<I", 4: "<Q", 5: "<H"}


def _asf_metadata(body: bytes, start: int, end: int) -> dict[tuple[int, str], int]:
    """Decode the Metadata Object's integer records, keyed by `(stream, name)`.

    This is where AE finds a WMV's pixel aspect (`AspectRatioX`/`AspectRatioY`)
    and its frame count (`NumberOfFrames`).
    """
    out: dict[tuple[int, str], int] = {}
    if start + 2 > end:
        return out
    pos = start + 2
    for _ in range(struct.unpack_from("<H", body, start)[0]):
        if pos + 12 > end:
            break
        _lang, stream, name_len, value_type = struct.unpack_from("<4H", body, pos)
        value_len = struct.unpack_from("<I", body, pos + 8)[0]
        name_at = pos + 12
        value_at = name_at + name_len
        if value_at + value_len > end:
            break
        fmt = _ASF_INT_TYPES.get(value_type)
        if fmt is not None and value_len >= struct.calcsize(fmt):
            name = body[name_at:value_at].decode("utf-16-le", "replace").rstrip("\x00")
            out[stream, name] = struct.unpack_from(fmt, body, value_at)[0]
        pos = value_at + value_len
    return out


def _probe_wmv(fp: IO[bytes]) -> MediaInfo:
    if fp.read(16) != _ASF_HEADER:
        raise ValueError("Not a valid ASF/WMV file (bad header GUID)")
    header_size = struct.unpack("<Q", fp.read(8))[0]
    fp.read(6)  # object count (u32) + 2 reserved bytes
    body = fp.read(max(0, header_size - 30))
    width = height = 0
    send_duration = play_duration = preroll = 0.0
    frame_rate = 0.0
    audio_sample_rate = 0.0
    has_audio = False
    video_stream = -1
    metadata: dict[tuple[int, str], int] = {}
    avg_frame_time: dict[int, int] = {}

    for guid, start, end in _asf_objects(body, 0, len(body)):
        size = end - start
        if guid == _ASF_FILE_PROPS and size >= 64:
            play_duration = struct.unpack_from("<Q", body, start + 40)[0] / 1e7
            send_duration = struct.unpack_from("<Q", body, start + 48)[0] / 1e7
            preroll = struct.unpack_from("<Q", body, start + 56)[0] / 1e3
        elif guid == _ASF_STREAM_PROPS and size >= 62:
            stream = struct.unpack_from("<H", body, start + 48)[0] & 0x7F
            if body[start : start + 4] == _ASF_VIDEO_PREFIX:
                video_stream = stream
                # Type-specific data at +54 begins with enc_width/height.
                width = struct.unpack_from("<I", body, start + 54)[0]
                height = struct.unpack_from("<I", body, start + 58)[0]
            elif body[start : start + 4] == _ASF_AUDIO_PREFIX:
                has_audio = True
                # Type-specific data at +54 is a WAVEFORMATEX; its
                # nSamplesPerSec follows wFormatTag(2) and nChannels(2).
                audio_sample_rate = float(struct.unpack_from("<I", body, start + 58)[0])
        elif guid == _ASF_EXT_STREAM_PROPS and size >= 64:
            stream = struct.unpack_from("<H", body, start + 48)[0]
            avg_frame_time[stream] = struct.unpack_from("<Q", body, start + 52)[0]
        elif guid == _ASF_METADATA:
            metadata = _asf_metadata(body, start, end)

    # Average Time Per Frame (100 ns units) is authoritative for AE: a 25 fps
    # file whose header claims 29.97 imports at 29.97. Without it, invert AE's
    # own duration rule below against the Metadata Object's frame count.
    avg = avg_frame_time.get(video_stream, 0)
    frames = metadata.get((video_stream, "NumberOfFrames"), 0)
    if avg:
        frame_rate = round(1e7 / avg, 3)
    elif frames > 1 and send_duration:
        frame_rate = round((frames - 1) / send_duration, 3)

    aspect_x = metadata.get((video_stream, "AspectRatioX"), 0)
    aspect_y = metadata.get((video_stream, "AspectRatioY"), 0)
    pixel_aspect = round(aspect_x / aspect_y, 5) if aspect_x and aspect_y else 1.0

    # AE reports the Send Duration rounded out to a whole frame, plus one:
    # a 1.96 s / 25 fps stream imports as 50 frames = 2.0 s, and the same
    # stream relabelled 29.97 fps imports as 60 frames = 2.002002 s.
    if frame_rate and send_duration:
        duration = (round(send_duration * frame_rate) + 1) / frame_rate
    elif send_duration:
        duration = send_duration
    else:
        duration = max(0.0, play_duration - preroll)
    return MediaInfo(
        width=width,
        height=height,
        duration=duration,
        frame_rate=frame_rate,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate,
        pixel_aspect=pixel_aspect,
        depth=_color_depth(False, 8) if width else 0,
    )


def _deep_color_depth(has_alpha: bool, bit_depth: int) -> int:
    """`_color_depth` for a file of `bit_depth` bits per channel: AE decodes
    anything deeper than 8 bits at 16 (AE 2026: 10- and 12-bit DPX are 48)."""
    return _color_depth(has_alpha, 8 if bit_depth <= 8 else 16)


def _probe_dpx_cineon(fp: IO[bytes]) -> MediaInfo:
    """Probe a DPX (SMPTE 268M) or Cineon (SMPTE V4.5) file header.

    Handles both byte orders for each format: DPX big-endian (`SDPX`) and
    little-endian (`XPDS`), Cineon big-endian (``0x802A5FD7``) and
    little-endian (``0xD75F2A80``).

    Args:
        fp: Readable binary stream positioned at the start of the file.

    Returns:
        A `MediaInfo` with width, height, bit_depth, and has_alpha filled in.
        Duration is 0 (still frame); pixel_aspect defaults to 1.0.

    Raises:
        ValueError: If the file is too short or has an unrecognised magic number.
    """
    header = fp.read(1408)  # 768-byte file info + 640-byte image info
    if len(header) < 1024:
        raise ValueError("Not a valid DPX/Cineon file (header too short)")

    magic = header[:4]

    # --- DPX (SMPTE 268M) ---
    if magic in (b"SDPX", b"XPDS"):
        endian = ">" if magic == b"SDPX" else "<"
        n_elem = struct.unpack(endian + "H", header[770:772])[0]
        width, height = struct.unpack(endian + "II", header[772:780])
        has_alpha = False
        bit_depth = 8
        for i in range(min(n_elem, 8)):
            offset = 780 + i * 72
            if offset + 24 > len(header):
                break
            desc, _, _, bits = struct.unpack("BBBB", header[offset + 20 : offset + 24])
            if i == 0:
                bit_depth = bits
            # Descriptor 4 = alpha-only, 51 = RGBA, 52 = ABGR.
            if desc in (4, 51, 52):
                has_alpha = True
        return MediaInfo(
            width=width,
            height=height,
            bit_depth=bit_depth,
            has_alpha=has_alpha,
            depth=_deep_color_depth(has_alpha, bit_depth),
        )

    # --- Cineon (SMPTE V4.5) ---
    if magic in (b"\x80\x2a\x5f\xd7", b"\xd7\x5f\x2a\x80"):
        endian = ">" if magic == b"\x80\x2a\x5f\xd7" else "<"
        # Byte 192 = orientation (u1), byte 193 = number_of_elements (u1).
        n_elem = header[193]
        has_alpha = n_elem > 3
        bit_depth = 8
        width, height = 0, 0
        for i in range(min(n_elem, 8)):
            offset = 196 + i * 28
            if offset + 12 > len(header):
                break
            _, _, bits, _ = struct.unpack("BBBB", header[offset : offset + 4])
            w, h = struct.unpack(endian + "II", header[offset + 4 : offset + 12])
            if i == 0:
                bit_depth = bits
                width, height = w, h
        return MediaInfo(
            width=width,
            height=height,
            bit_depth=bit_depth,
            has_alpha=has_alpha,
            depth=_deep_color_depth(has_alpha, bit_depth),
        )

    raise ValueError("Not a valid DPX/Cineon file (bad magic number)")


def _probe_heif(fp: IO[bytes]) -> MediaInfo:
    """Probe a HEIF/HEIC (ISO/IEC 23008-12) still image.

    Walks the ISOBMFF box tree (`meta` -> `iprp` -> `ipco`) for `ispe`
    (dimensions), `pixi` (bit depth) and an `auxC` alpha item. Accepts any
    `ftyp` whose major or compatible brands include `heic`, `heix`, `mif1`
    or `heif`.

    Raises:
        ValueError: If the file is too short, has no HEIF brand, or no `ispe`.
    """
    data = fp.read()
    if len(data) < 12:
        raise ValueError("Not a valid HEIF file (too short)")

    ftyp_size = _u(data, 0, 4)
    if data[4:8] != b"ftyp" or ftyp_size < 16 or ftyp_size > len(data):
        raise ValueError("Not a valid HEIF file (missing ftyp box)")
    heif_brands = {b"heic", b"heix", b"mif1", b"heif"}
    major = data[8:12]
    compat = {data[i : i + 4] for i in range(16, ftyp_size, 4)}
    if major not in heif_brands and not (compat & heif_brands):
        raise ValueError("Not a valid HEIF file (no HEIF brand in ftyp)")

    width = height = 0
    bit_depth = 8
    has_alpha = False
    for a1, b1, e1 in _atoms(data, 0, len(data)):
        if a1 != b"meta":
            continue
        # meta is a full box: version(1) + flags(3) precede its children.
        for a2, b2, e2 in _atoms(data, b1 + 4, e1):
            if a2 != b"iprp":
                continue
            for a3, b3, e3 in _atoms(data, b2, e2):
                if a3 != b"ipco":
                    continue
                for a4, b4, e4 in _atoms(data, b3, e3):
                    if a4 == b"ispe" and width == 0:
                        # ispe is a full box: version(4) + width(4) + height(4).
                        width = _u(data, b4 + 4, 4)
                        height = _u(data, b4 + 8, 4)
                    elif a4 == b"pixi" and bit_depth == 8:
                        nc = data[b4 + 4] if b4 + 5 <= e4 else 0
                        if nc and b4 + 5 + nc <= e4:
                            bit_depth = data[b4 + 5]
                    elif a4 == b"auxC":
                        # Null-terminated URN after version+flags; the alpha
                        # plane's is urn:mpeg:hevc:2015:auxid:1.
                        urn = data[b4 + 4 : e4].split(b"\x00", 1)[0]
                        if b"auxid" in urn:
                            has_alpha = True
    if width == 0:
        raise ValueError("Not a valid HEIF file (no ispe box found)")
    return MediaInfo(
        width=width,
        height=height,
        bit_depth=bit_depth,
        has_alpha=has_alpha,
        depth=_deep_color_depth(has_alpha, bit_depth),
    )


# ---------------------------------------------------------------------------
# MXF - header metadata (SMPTE ST 377-1 KLV local sets; video, audio or both)
# ---------------------------------------------------------------------------

# Partition pack keys share this prefix; byte 14 is the partition kind
# (header 02, body 03, footer 04) and byte 15 its status.
_MXF_PARTITION_PREFIX = bytes.fromhex("060e2b34020501010d01020101")
_MXF_PRIMER_KEY = bytes.fromhex("060e2b34020501010d01020101050100")
# Header-metadata local sets; byte 14 is the set type.
_MXF_LOCAL_SET_PREFIX = bytes.fromhex("060e2b34025301010d01010101")
_MXF_FILL_SUFFIX = bytes.fromhex("0301021001000000")
_MXF_RUN_IN_MAX = 65536

_MXF_SEQUENCE = 0x0F
_MXF_SOURCE_CLIP = 0x11
_MXF_TIMECODE = 0x14
_MXF_MATERIAL_PACKAGE = 0x36
_MXF_SOURCE_PACKAGE = 0x37
_MXF_MULTIPLE_DESCRIPTOR = 0x44
_MXF_PICTURE_DESCRIPTORS = frozenset({0x27, 0x28, 0x29, 0x51})
_MXF_RGBA_DESCRIPTOR = 0x29
_MXF_SOUND_DESCRIPTORS = frozenset({0x42, 0x47, 0x48})

# Local tags (ST 377-1 Annex B and the essence mapping documents).
_MXF_INSTANCE_UID = 0x3C0A
_MXF_PACKAGE_UID = 0x4401
_MXF_PACKAGE_TRACKS = 0x4403
_MXF_PACKAGE_DESCRIPTOR = 0x4701
_MXF_TRACK_ID = 0x4801
_MXF_TRACK_SEQUENCE = 0x4803
_MXF_EDIT_RATE = 0x4B01
_MXF_DATA_DEFINITION = 0x0201
_MXF_DURATION = 0x0202
_MXF_COMPONENTS = 0x1001
_MXF_SOURCE_PACKAGE_ID = 0x1101
_MXF_SOURCE_TRACK_ID = 0x1102
_MXF_START_TIMECODE = 0x1501
_MXF_DROP_FRAME = 0x1503
_MXF_SUB_DESCRIPTORS = 0x3F01
_MXF_LINKED_TRACK_ID = 0x3006
_MXF_SAMPLE_RATE = 0x3001
_MXF_ESSENCE_CONTAINER = 0x3004
_MXF_FRAME_LAYOUT = 0x320C
_MXF_STORED_WIDTH = 0x3203
_MXF_STORED_HEIGHT = 0x3202
_MXF_SAMPLED_HEIGHT = 0x3204
_MXF_DISPLAY_HEIGHT = 0x3208
_MXF_DISPLAY_WIDTH = 0x3209
_MXF_ASPECT_RATIO = 0x320E
_MXF_FIELD_DOMINANCE = 0x3212
_MXF_PICTURE_CODING = 0x3201
_MXF_COMPONENT_DEPTH = 0x3301
_MXF_ALPHA_SAMPLE_DEPTH = 0x3309
_MXF_PIXEL_LAYOUT = 0x3401
_MXF_AUDIO_SAMPLING_RATE = 0x3D03
_MXF_CHANNEL_COUNT = 0x3D07

# Picture essence coding labels After Effects decodes, by the item designator
# (UL bytes 8-15; the version byte 7 varies between writers). AE 2026 refuses
# the whole file, audio included, for any other coding (an FFV1 MXF opens as
# "unsupported format").
_MXF_PICTURE_CODINGS = (
    bytes.fromhex("0401020201"),  # MPEG-2, MPEG-4, AVC, HEVC families
    bytes.fromhex("0401020202"),  # DV
    bytes.fromhex("040102020301"),  # JPEG 2000
    bytes.fromhex("040102020306"),  # ProRes
    bytes.fromhex("0401020271"),  # VC-3 (DNxHD / DNxHR)
    bytes.fromhex("0e04020102040100"),  # Avid DNxHD
    bytes.fromhex("0e15000500013000"),  # HEVC long GOP 4:2:2
)
_MXF_DV_CODING = bytes.fromhex("0401020202")
_MXF_VC3_CONTAINER = bytes.fromhex("0d01030102110100")

# DV pixel aspect presets by the coding label's last two designator bytes
# (AE 2026: the SD families use the D1/DV NTSC and PAL presets, 16:9 or not;
# DVCPRO HD 1080i60 is 3/2 and the other HD ones 4/3). SD DV always
# separates fields lower first.
_MXF_DV_NTSC = {(1, 1), (2, 1), (2, 3)}
_MXF_DV_PAL = {(1, 2), (2, 2), (2, 4)}
_MXF_DV_HD = {(2, 5): (3, 2), (2, 6): (4, 3), (2, 7): (4, 3), (2, 8): (4, 3)}
_DV_NTSC_ASPECT = ((10, 11), (40, 33))
_DV_PAL_ASPECT = ((128, 117), (512, 351))

# The D1 frame sizes whose pixel aspect AE snaps to a preset when the
# computed one is within 5 % of it (AE 2026: 720x576 4:3 -> 768/702, 16:9
# -> 1024/702, 3:2 -> 40/33, 2:1 and 1:1 kept; 720x486 4:3 -> 10/11, 16:9
# -> 40/33; 720x480 and 704x576 keep the computed aspect). 720x608 and
# 720x512 import as 576 and 486 lines (the VBI lines are dropped). The PAL
# presets are stored unreduced, as AE writes them.
_MXF_D1_HEIGHTS = {608: 576, 512: 486, 576: 576, 486: 486}
_D1_ASPECTS = ((10, 11), (40, 33), (768, 702), (1024, 702))


def _mxf_ber(data: bytes, pos: int) -> tuple[int, int]:
    """A BER length at `pos`: `(length, position after it)`."""
    first = data[pos]
    if first < 0x80:
        return first, pos + 1
    count = first & 0x7F
    return int.from_bytes(data[pos + 1 : pos + 1 + count], "big"), pos + 1 + count


def _mxf_batch(value: bytes) -> list[bytes]:
    """The items of a batch property (u32 count, u32 item size, items)."""
    if len(value) < 8:
        return []
    count, size = struct.unpack(">II", value[:8])
    # A corrupt count would otherwise build billions of empty items.
    count = min(count, (len(value) - 8) // size) if size else 0
    return [value[8 + i * size : 8 + (i + 1) * size] for i in range(count)]


def _mxf_rational(value: bytes | None) -> Fraction | None:
    if value is None or len(value) < 8:
        return None
    num, den = struct.unpack(">II", value[:8])
    return Fraction(num, den) if num > 0 and den > 0 else None


def _mxf_u(value: bytes | None) -> int | None:
    return int.from_bytes(value, "big") if value else None


class _MxfSet(NamedTuple):
    kind: int
    props: dict[int, bytes]


def _mxf_header_sets(fp: IO[bytes]) -> tuple[bytes, dict[bytes, _MxfSet]]:
    """The header partition's operational pattern and metadata sets by
    instance UID (dynamic tags, above 0x7FFF, are left out)."""
    head = fp.read(_MXF_RUN_IN_MAX + 16)
    pos = head.find(_MXF_PARTITION_PREFIX)
    if pos < 0 or head[pos + 13] != 0x02:
        raise ValueError("Not a valid MXF file (no header partition pack)")
    fp.seek(pos)
    data = fp.read(16 + 9)
    length, vpos = _mxf_ber(data, 16)
    fp.seek(pos + vpos)
    pack = fp.read(length)
    # major, minor, KAG size, this/previous/footer partition, header and
    # index byte counts, index SID, body offset, body SID, operational pattern.
    operational_pattern = pack[64:80]
    # The header metadata runs from the partition pack to the first index
    # table segment, essence element or next partition pack: walk the KLV
    # packets by their lengths, reading only the local sets.
    sets: dict[bytes, _MxfSet] = {}
    pos += vpos + length
    while True:
        fp.seek(pos)
        data = fp.read(16 + 9)
        if len(data) < 17:
            break
        key = data[:16]
        length, vpos = _mxf_ber(data, 16)
        if key[:13] == _MXF_LOCAL_SET_PREFIX:
            fp.seek(pos + vpos)
            body = fp.read(length)
            props: dict[int, bytes] = {}
            p = 0
            while p + 4 <= len(body):
                tag, size = struct.unpack(">HH", body[p : p + 4])
                if tag < 0x8000:
                    props[tag] = body[p + 4 : p + 4 + size]
                p += 4 + size
            sets[props.get(_MXF_INSTANCE_UID, key + pos.to_bytes(4, "big"))] = _MxfSet(
                key[14], props
            )
        elif key[:13] == _MXF_PARTITION_PREFIX and key[13] != 0x05:
            break  # the next partition pack (0x05 is the primer pack)
        elif key[:8] != _MXF_PRIMER_KEY[:8] and key[8:16] != _MXF_FILL_SUFFIX:
            break  # an index table segment or the first essence element
        pos += vpos + length
    return operational_pattern, sets


def _mxf_track_kind(
    sets: dict[bytes, _MxfSet], track: _MxfSet
) -> tuple[int, int, _MxfSet | None]:
    """`(group, kind, sequence)` of a track from its sequence's data
    definition: group 2 is essence (kind 1 picture, 2 sound, 3 data), group 1
    a timecode track."""
    sequence = sets.get(track.props.get(_MXF_TRACK_SEQUENCE, b""))
    if sequence is None:
        return 0, 0, None
    definition = sequence.props.get(_MXF_DATA_DEFINITION, b"")
    if len(definition) < 16 or definition[8:11] != b"\x01\x03\x02":
        return 0, 0, sequence
    return definition[11], definition[12], sequence


def _mxf_first_component(
    sets: dict[bytes, _MxfSet], sequence: _MxfSet, kind: int
) -> _MxfSet | None:
    for ref in _mxf_batch(sequence.props.get(_MXF_COMPONENTS, b"")):
        component = sets.get(ref[:16])
        if component is not None and component.kind == kind:
            return component
    return None


def _mxf_descriptor(
    sets: dict[bytes, _MxfSet], clip: _MxfSet | None, kinds: frozenset[int]
) -> _MxfSet | None:
    """The essence descriptor of the file package track a source clip points
    at (a multiple descriptor's sub-descriptor linked to that track), or the
    first descriptor of a kind in `kinds` when the clip cannot be followed."""
    package_uid = (
        clip.props.get(_MXF_SOURCE_PACKAGE_ID, b"") if clip is not None else b""
    )
    track_id = (
        _mxf_u(clip.props.get(_MXF_SOURCE_TRACK_ID)) if clip is not None else None
    )
    candidates: list[_MxfSet] = []
    for package in sets.values():
        if package.kind != _MXF_SOURCE_PACKAGE:
            continue
        descriptor = sets.get(package.props.get(_MXF_PACKAGE_DESCRIPTOR, b""))
        if descriptor is None:
            continue
        subs = [descriptor]
        if descriptor.kind == _MXF_MULTIPLE_DESCRIPTOR:
            subs = [
                sub
                for ref in _mxf_batch(descriptor.props.get(_MXF_SUB_DESCRIPTORS, b""))
                for sub in (sets.get(ref[:16]),)
                if sub is not None
            ]
        matches = [sub for sub in subs if sub.kind in kinds]
        if package.props.get(_MXF_PACKAGE_UID) == package_uid:
            linked = [
                sub
                for sub in matches
                if _mxf_u(sub.props.get(_MXF_LINKED_TRACK_ID)) == track_id
            ]
            if linked or matches:
                return (linked or matches)[0]
        candidates.extend(matches)
    return candidates[0] if candidates else None


def _d1_pixel_aspect(aspect: Fraction, width: int, height: int) -> tuple[int, int]:
    """`(dividend, divisor)` AE stores for `aspect` at `width` x `height`: the
    D1 preset within 5 % of it at the D1 frame sizes (see `_D1_ASPECTS`),
    else the reduced fraction."""
    if width == 720 and height in (576, 486):
        for preset in _D1_ASPECTS:
            if abs(preset[0] / preset[1] / float(aspect) - 1.0) < 0.05:
                return preset
    return aspect.numerator, aspect.denominator


def _mxf_picture_aspect(
    descriptor: _MxfSet, width: int, height: int, interlaced: bool
) -> tuple[tuple[int, int], int]:
    """`((dividend, divisor), field order)` of a picture descriptor as AE
    2026 imports it (see `_D1_ASPECTS` and the DV presets)."""
    coding = descriptor.props.get(_MXF_PICTURE_CODING, b"")
    dar = _mxf_rational(descriptor.props.get(_MXF_ASPECT_RATIO))
    wide = dar == Fraction(16, 9)
    field_order = 0
    if interlaced:
        dominance = _mxf_u(descriptor.props.get(_MXF_FIELD_DOMINANCE))
        field_order = 1 if dominance in (None, 1) else 2
    if coding[8:13] == _MXF_DV_CODING:
        family = (coding[13], coding[14])
        if family in _MXF_DV_NTSC:
            return _DV_NTSC_ASPECT[wide], 2 if interlaced else 0
        if family in _MXF_DV_PAL:
            return _DV_PAL_ASPECT[wide], 2 if interlaced else 0
        if family in _MXF_DV_HD:
            return _MXF_DV_HD[family], field_order
    if dar is None or width <= 0 or height <= 0:
        return (1, 1), field_order
    aspect = dar * height / width
    if aspect.numerator > 10000 or aspect.denominator > 10000:
        aspect = Fraction(int(float(aspect) * 10000), 10000)
    return _d1_pixel_aspect(aspect, width, height), field_order


def _probe_mxf(fp: IO[bytes]) -> MediaInfo:
    """Probe an MXF file the way After Effects 2026 imports it.

    The material package's picture track gives the duration (its first
    source clip, in frames) and its file-package descriptor the size, frame
    rate (the descriptor's sample rate), field layout, pixel aspect, bit
    depth and alpha; its sound tracks the audio. A file without a picture
    track is audio-only (0x0 pixels). Measured on AE 2026 against OP1a and
    OP-Atom files of every codec it decodes (see `_MXF_PICTURE_CODINGS`).

    Raises:
        ValueError: If the file is not an MXF, carries no picture or sound
            essence, or codes its pictures in a way After Effects cannot
            decode (AE refuses such a file outright).
    """
    operational_pattern, sets = _mxf_header_sets(fp)
    packages = [s for s in sets.values() if s.kind == _MXF_MATERIAL_PACKAGE]
    if not packages:
        packages = [s for s in sets.values() if s.kind == _MXF_SOURCE_PACKAGE]
    picture: tuple[_MxfSet, _MxfSet] | None = None
    sound: list[tuple[_MxfSet, _MxfSet]] = []
    timecode: _MxfSet | None = None
    for package in packages:
        for ref in _mxf_batch(package.props.get(_MXF_PACKAGE_TRACKS, b"")):
            track = sets.get(ref[:16])
            if track is None:
                continue
            group, kind, sequence = _mxf_track_kind(sets, track)
            if sequence is None:
                continue
            if group == 2 and kind == 1 and picture is None:
                picture = (track, sequence)
            elif group == 2 and kind == 2:
                sound.append((track, sequence))
            elif group == 1 and timecode is None:
                timecode = _mxf_first_component(sets, sequence, _MXF_TIMECODE)
        if picture is not None or sound:
            break
    if picture is None and not sound:
        raise ValueError("MXF file has no picture or sound track")

    has_audio = bool(sound)
    audio_sample_rate = 0.0
    audio_channels = 0
    descriptors: list[_MxfSet] = []
    for _track, sequence in sound:
        clip = _mxf_first_component(sets, sequence, _MXF_SOURCE_CLIP)
        descriptor = _mxf_descriptor(sets, clip, _MXF_SOUND_DESCRIPTORS)
        # Tracks whose clip cannot be followed (an OP-Atom file's external
        # packages) all fall back to the same descriptor: count it once.
        if descriptor is not None and descriptor not in descriptors:
            descriptors.append(descriptor)
    for descriptor in descriptors:
        rate = _mxf_rational(descriptor.props.get(_MXF_AUDIO_SAMPLING_RATE))
        if rate is not None and not audio_sample_rate:
            audio_sample_rate = float(round(rate))
        audio_channels += _mxf_u(descriptor.props.get(_MXF_CHANNEL_COUNT)) or 0

    if picture is None:
        if not audio_sample_rate:
            raise ValueError("MXF sound track has no sample rate")
        # Audio-only: the duration is the sound clip's length in its track's
        # edit units (samples at the sample rate for a PCM OP-Atom file).
        track, sequence = sound[0]
        clip = _mxf_first_component(sets, sequence, _MXF_SOURCE_CLIP) or sequence
        edit_rate = _mxf_rational(track.props.get(_MXF_EDIT_RATE)) or Fraction(1)
        units = _mxf_u(clip.props.get(_MXF_DURATION)) or 0
        duration = units / edit_rate
        return MediaInfo(
            duration=float(duration),
            frames=round(duration * audio_sample_rate),
            has_audio=True,
            audio_sample_rate=audio_sample_rate,
            audio_channels=audio_channels,
        )

    track, sequence = picture
    clip = _mxf_first_component(sets, sequence, _MXF_SOURCE_CLIP)
    descriptor = _mxf_descriptor(sets, clip, _MXF_PICTURE_DESCRIPTORS)
    if descriptor is None:
        raise ValueError("MXF file has no picture descriptor")
    coding = descriptor.props.get(_MXF_PICTURE_CODING, b"")
    if not any(coding[8:16].startswith(c) for c in _MXF_PICTURE_CODINGS):
        raise ValueError(
            "After Effects cannot decode the MXF picture coding "
            f"{coding.hex() or 'unknown'}"
        )
    container = descriptor.props.get(_MXF_ESSENCE_CONTAINER, b"")
    if operational_pattern[12] == 0x10 and container[8:16] == _MXF_VC3_CONTAINER:
        # AE refuses an OP-Atom DNxHD/DNxHR file whose container label says
        # frame-wrapped (what ffmpeg writes around its clip-wrapped essence);
        # the same file relabelled clip-wrapped imports (AE 2026).
        raise ValueError(
            "After Effects cannot open an OP-Atom VC-3 MXF labelled frame-wrapped"
        )

    layout = _mxf_u(descriptor.props.get(_MXF_FRAME_LAYOUT))
    interlaced = layout == 1
    stored_w = _mxf_u(descriptor.props.get(_MXF_STORED_WIDTH)) or 0
    stored_h = _mxf_u(descriptor.props.get(_MXF_STORED_HEIGHT)) or 0
    display_w = _mxf_u(descriptor.props.get(_MXF_DISPLAY_WIDTH))
    display_h = _mxf_u(descriptor.props.get(_MXF_DISPLAY_HEIGHT))
    if display_w is not None and display_h is not None:
        width, height = display_w, display_h
        # A field-coded descriptor states the field height; AE doubles a
        # display height that is clearly a field's.
        if interlaced and stored_h and height / stored_h < 1.5:
            height *= 2
    else:
        width = stored_w
        height = stored_h * (2 if interlaced else 1)
        if height == 1088:
            height = 1080
    if layout is None and height and width / height >= 2.45:
        interlaced = True
        height *= 2
    sampled_h = _mxf_u(descriptor.props.get(_MXF_SAMPLED_HEIGHT))
    visible = display_h if display_h is not None else sampled_h
    if visible and stored_h and visible < stored_h:
        height = visible * (2 if interlaced else 1)
    if width == 720:
        height = _MXF_D1_HEIGHTS.get(height, height)

    aspect, field_order = _mxf_picture_aspect(descriptor, width, height, interlaced)
    rate = _mxf_rational(descriptor.props.get(_MXF_SAMPLE_RATE)) or _mxf_rational(
        track.props.get(_MXF_EDIT_RATE)
    )
    if rate is None:
        raise ValueError("MXF picture descriptor has no sample rate")
    frames = _mxf_u((clip or sequence).props.get(_MXF_DURATION)) or 0
    bits = _mxf_u(descriptor.props.get(_MXF_COMPONENT_DEPTH)) or 8
    if descriptor.kind == _MXF_RGBA_DESCRIPTOR:
        layout_codes = descriptor.props.get(_MXF_PIXEL_LAYOUT, b"")
        has_alpha = b"A" in layout_codes[::2]
    else:
        has_alpha = bool(_mxf_u(descriptor.props.get(_MXF_ALPHA_SAMPLE_DEPTH)))
    timecode_start = 0
    drop_frame = False
    if timecode is not None:
        timecode_start = _mxf_u(timecode.props.get(_MXF_START_TIMECODE)) or 0
        drop_frame = bool(_mxf_u(timecode.props.get(_MXF_DROP_FRAME)))
    frame_rate = round(float(rate), 3)  # AE stores the 3-decimal rate
    if not frame_rate:
        raise ValueError("MXF picture descriptor has no sample rate")
    return MediaInfo(
        width=width,
        height=height,
        duration=frames / frame_rate,
        frames=frames,
        frame_rate=frame_rate,
        has_alpha=has_alpha,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate,
        pixel_aspect=aspect[0] / aspect[1],
        bit_depth=bits,
        depth=_color_depth(has_alpha, 8 if bits <= 8 else 16),
        audio_channels=audio_channels,
        field_order=field_order,
        field_label=width > 0,
        timecode_start=timecode_start,
        timecode_drop_frame=drop_frame,
        pixel_aspect_terms=aspect,
    )


# ---------------------------------------------------------------------------
# MPEG transport stream (.ts, .m2ts, .mts, .m2t) - PAT/PMT, PES, then the
# MPEG-1/2 or H.264 elementary stream (AE 2026 import)
# ---------------------------------------------------------------------------

#: PMT stream types AE imports as video: MPEG-1/2, H.264, H.265 and MPEG-4
#: part 2 (which py_aep cannot size).
_TS_AVC_VIDEO = 0x1B
_TS_HEVC_VIDEO = 0x24
_TS_MPEG4_VIDEO = 0x10
_TS_VIDEO_TYPES = frozenset(
    {0x01, 0x02, _TS_AVC_VIDEO, _TS_HEVC_VIDEO, _TS_MPEG4_VIDEO}
)
#: PMT stream types AE imports as audio and their coding: MPEG-1 layers
#: (0x03, 0x04), ADTS and LATM AAC (0x0F, 0x11), Blu-ray LPCM (0x80), AC-3
#: and its relatives (0x81-0x87). Private PES data (0x06) is coded by its
#: AC-3, E-AC-3 or DTS descriptor, or sniffed (`_ts_sniff_audio`).
_TS_AUDIO_KINDS = {
    0x03: "mpa",
    0x04: "mpa",
    0x0F: "aac",
    0x11: "aac",
    0x80: "lpcm",
    0x81: "ac3",
    0x82: "dts",
    0x83: "truehd",
    0x84: "eac3",
    0x85: "dts",
    0x86: "dts",
    0x87: "eac3",
}
_TS_DESCRIPTOR_KINDS = {0x6A: "ac3", 0x7A: "eac3", 0x7B: "dts"}
#: MPEG-2 `aspect_ratio_information` -> display aspect (1 is square pixels).
_MPEG_DISPLAY_ASPECT = {2: Fraction(4, 3), 3: Fraction(16, 9), 4: Fraction(221, 100)}
#: Blu-ray LPCM channel assignment -> channels (mono and 3-channel layouts
#: occupy an even number of sample slots).
_LPCM_CHANNELS = {1: 1, 3: 2, 4: 3, 5: 4, 6: 4, 7: 5, 8: 6, 9: 6, 10: 7, 11: 8}
_LPCM_RATES = {1: 48000.0, 4: 96000.0, 5: 192000.0}
#: H.264 VUI `aspect_ratio_idc` -> sample aspect (Table E-1; 255 = explicit).
_H264_SAR = {
    1: (1, 1),
    2: (12, 11),
    3: (10, 11),
    4: (16, 11),
    5: (40, 33),
    6: (24, 11),
    7: (20, 11),
    8: (32, 11),
    9: (80, 33),
    10: (18, 11),
    11: (15, 11),
    12: (64, 33),
    13: (160, 99),
    14: (4, 3),
    15: (3, 2),
    16: (2, 1),
}
#: MPEG-1 layer II bit rates (kbit/s) by header index (0: free, 15: bad).
_MP2_BITRATES = (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0)
#: AC-3 bit rates (kbit/s) by `frmsizecod >> 1`.
_AC3_BITRATES = (
    32,
    40,
    48,
    56,
    64,
    80,
    96,
    112,
    128,
    160,
    192,
    224,
    256,
    320,
    384,
    448,
    512,
    576,
    640,
)


class _TsStream(NamedTuple):
    pid: int
    stream_type: int
    kind: str
    """An audio stream's coding (`_TS_AUDIO_KINDS`), `""` for video and for a
    private stream whose first frame has not been sniffed yet."""


class _TsProgram(NamedTuple):
    video: _TsStream | None
    audio: tuple[_TsStream, ...]


def _ts_packet_layout(data: bytes) -> tuple[int, int]:
    """`(packet size, sync byte offset)`: 188-byte packets, or the 192-byte
    packets of a Blu-ray/AVCHD stream (a 4-byte timestamp before each)."""
    for size, offset in ((188, 0), (192, 4)):
        if all(
            data[offset + i * size] == 0x47
            for i in range(4)
            if offset + i * size < len(data)
        ):
            return size, offset
    raise ValueError("Not an MPEG transport stream (no packet sync)")


def _ts_payload(packet: bytes, offset: int) -> tuple[int, bool, bytes]:
    """`(pid, payload unit start, payload)` of one packet (empty payload for
    an adaptation-field-only or errored packet)."""
    if packet[offset + 1] & 0x80:  # transport error
        return 0x1FFF, False, b""
    pid = (packet[offset + 1] & 0x1F) << 8 | packet[offset + 2]
    control = (packet[offset + 3] >> 4) & 0x3
    start = offset + 4
    if control & 0x2:
        start += 1 + packet[start]
    if not control & 0x1 or start > len(packet):
        return pid, False, b""
    return pid, bool(packet[offset + 1] & 0x40), packet[start:]


def _ts_section(payload: bytes) -> bytes:
    """The PSI section body of a payload-unit-start packet, CRC excluded."""
    start = 1 + payload[0]  # pointer_field
    length = (payload[start + 1] & 0x0F) << 8 | payload[start + 2]
    return payload[start + 3 : start + 3 + length - 4]


def _ts_packets(
    fp: IO[bytes], size: int, offset: int
) -> Iterator[tuple[int, bool, bytes]]:
    """`(pid, payload unit start, payload)` of every packet from the start
    of the file, read in blocks so a multi-gigabyte stream is never held
    whole."""
    fp.seek(0)
    while True:
        block = fp.read(size * 4096)
        if len(block) < size:
            return
        for pos in range(0, len(block) - size + 1, size):
            yield _ts_payload(block[pos : pos + size], offset)


def _ts_program(fp: IO[bytes], size: int, offset: int) -> _TsProgram:
    """The first program's video stream and audio streams (PAT, then PMT)."""
    pmt_pid = None
    for pid, start, payload in _ts_packets(fp, size, offset):
        if pid == 0 and start and payload:
            section = _ts_section(payload)
            for i in range(5, len(section) - 3, 4):
                if section[i] << 8 | section[i + 1]:
                    pmt_pid = (section[i + 2] & 0x1F) << 8 | section[i + 3]
                    break
            break
    if pmt_pid is None:
        raise ValueError("Not an MPEG transport stream (no program association table)")
    for pid, start, payload in _ts_packets(fp, size, offset):
        if pid != pmt_pid or not start or not payload:
            continue
        section = _ts_section(payload)
        video = None
        audio: list[_TsStream] = []
        i = 9 + ((section[7] & 0x0F) << 8 | section[8])  # skip program_info
        while i + 5 <= len(section):
            stream_type = section[i]
            es_pid = (section[i + 1] & 0x1F) << 8 | section[i + 2]
            info_len = (section[i + 3] & 0x0F) << 8 | section[i + 4]
            tags = set()
            j = i + 5
            while j + 2 <= i + 5 + info_len:
                tags.add(section[j])
                j += 2 + section[j + 1]
            kind = _TS_AUDIO_KINDS.get(stream_type)
            if kind is None and stream_type == 0x06:
                kind = next(
                    (
                        _TS_DESCRIPTOR_KINDS[t]
                        for t in tags
                        if t in _TS_DESCRIPTOR_KINDS
                    ),
                    "",
                )
            if kind is not None:
                audio.append(_TsStream(es_pid, stream_type, kind))
            elif video is None and stream_type in _TS_VIDEO_TYPES:
                video = _TsStream(es_pid, stream_type, "")
            i += 5 + info_len
        return _TsProgram(video, tuple(audio))
    raise ValueError("Not an MPEG transport stream (no program map table)")


def _ts_elementary_stream(
    fp: IO[bytes], size: int, offset: int, pid: int
) -> tuple[bytes, list[int]]:
    """The PES payloads of `pid` concatenated into its elementary stream,
    and the presentation timestamps (90 kHz) of its PES packets in order."""
    out = bytearray()
    stamps = []
    for packet_pid, start, payload in _ts_packets(fp, size, offset):
        if packet_pid != pid or not payload:
            continue
        if start and payload[:3] == b"\x00\x00\x01":
            if len(payload) >= 14 and payload[7] & 0x80:
                stamps.append(
                    (payload[9] >> 1 & 0x7) << 30
                    | payload[10] << 22
                    | (payload[11] >> 1) << 15
                    | payload[12] << 7
                    | payload[13] >> 1
                )
            payload = payload[_pes_payload_start(payload, 0, len(payload)) :]
        out += payload
    return bytes(out), stamps


def _nal_units(es: bytes) -> Iterator[tuple[int, int]]:
    """`(start, end)` of every NAL unit payload (after its start code)."""
    pos = es.find(b"\x00\x00\x01")
    while pos >= 0:
        start = pos + 3
        nxt = es.find(b"\x00\x00\x01", start)
        end = len(es) if nxt < 0 else nxt
        while end > start and es[end - 1] == 0 and nxt >= 0:
            end -= 1  # a 4-byte start code's leading zero
        yield start, end
        pos = nxt


class _H264Sps(NamedTuple):
    width: int
    height: int
    interlaced: bool
    bit_depth: int
    sar: tuple[int, int] | None
    fps: float | None


def _h264_scaling_list(bits: str, pos: int, size: int) -> int:
    """Skip one `scaling_list()`: the position after it."""
    last = next_scale = 8
    for _ in range(size):
        if next_scale:
            code, pos = _exp_golomb(bits, pos)
            delta = (code + 1) // 2 if code % 2 else -(code // 2)  # se(v)
            next_scale = (last + delta + 256) % 256
        last = next_scale or last
    return pos


def _h264_sps(rbsp: bytes) -> _H264Sps:
    """Decode a sequence parameter set (NAL header byte excluded): the frame
    size after cropping, the frame coding, bit depth, VUI sample aspect and
    timing."""
    profile = rbsp[0]
    bits = "".join(f"{byte:08b}" for byte in rbsp[3:])
    _, pos = _exp_golomb(bits, 0)  # seq_parameter_set_id
    chroma_format = 1
    bit_depth = 8
    if profile in _AVC_HIGH_PROFILES:
        chroma_format, pos = _exp_golomb(bits, pos)
        if chroma_format == 3:
            pos += 1  # separate_colour_plane_flag
        luma_minus8, pos = _exp_golomb(bits, pos)
        bit_depth = 8 + luma_minus8
        _, pos = _exp_golomb(bits, pos)  # bit_depth_chroma_minus8
        pos += 1  # qpprime_y_zero_transform_bypass_flag
        if bits[pos] == "1":  # seq_scaling_matrix_present_flag
            pos += 1
            for i in range(8 if chroma_format != 3 else 12):
                present, pos = bits[pos] == "1", pos + 1
                if present:
                    pos = _h264_scaling_list(bits, pos, 16 if i < 6 else 64)
        else:
            pos += 1
    _, pos = _exp_golomb(bits, pos)  # log2_max_frame_num_minus4
    poc_type, pos = _exp_golomb(bits, pos)
    if poc_type == 0:
        _, pos = _exp_golomb(bits, pos)
    elif poc_type == 1:
        pos += 1
        _, pos = _exp_golomb(bits, pos)
        _, pos = _exp_golomb(bits, pos)
        cycle, pos = _exp_golomb(bits, pos)
        for _ in range(cycle):
            _, pos = _exp_golomb(bits, pos)
    _, pos = _exp_golomb(bits, pos)  # max_num_ref_frames
    pos += 1  # gaps_in_frame_num_value_allowed_flag
    width_mbs, pos = _exp_golomb(bits, pos)
    height_units, pos = _exp_golomb(bits, pos)
    frame_mbs_only = bits[pos] == "1"
    pos += 1
    if not frame_mbs_only:
        pos += 1  # mb_adaptive_frame_field_flag
    pos += 1  # direct_8x8_inference_flag
    width = (width_mbs + 1) * 16
    height = (2 - frame_mbs_only) * (height_units + 1) * 16
    if bits[pos] == "1":  # frame_cropping_flag
        pos += 1
        crop = []
        for _ in range(4):
            value, pos = _exp_golomb(bits, pos)
            crop.append(value)
        unit_x = 1 if chroma_format in (0, 3) else 2
        unit_y = (1 if chroma_format != 1 else 2) * (2 - frame_mbs_only)
        width -= unit_x * (crop[0] + crop[1])
        height -= unit_y * (crop[2] + crop[3])
    else:
        pos += 1
    sar = None
    fps = None
    if bits[pos] == "1":  # vui_parameters_present_flag
        sar, pos = _vui_aspect_and_signal(bits, pos + 1)
        units, scale = _vui_timing(bits, pos)
        if units and scale:
            fps = scale / (2 * units)
    return _H264Sps(width, height, not frame_mbs_only, bit_depth, sar, fps)


def _vui_aspect_and_signal(bits: str, pos: int) -> tuple[tuple[int, int] | None, int]:
    """The sample aspect of the VUI fields H.264 and H.265 share (aspect
    ratio, overscan, video signal type, chroma location), and the position
    after them."""
    sar = None
    if bits[pos] == "1":  # aspect_ratio_info_present_flag
        idc = int(bits[pos + 1 : pos + 9], 2)
        pos += 9
        if idc == 255:
            sar = (int(bits[pos : pos + 16], 2), int(bits[pos + 16 : pos + 32], 2))
            pos += 32
        else:
            sar = _H264_SAR.get(idc)
    else:
        pos += 1
    if bits[pos] == "1":  # overscan_info_present_flag
        pos += 1
    pos += 1
    if bits[pos] == "1":  # video_signal_type_present_flag
        pos += 5
        if bits[pos] == "1":  # colour_description_present_flag
            pos += 24
        pos += 1
    else:
        pos += 1
    if bits[pos] == "1":  # chroma_loc_info_present_flag
        _, pos = _exp_golomb(bits, pos + 1)
        _, pos = _exp_golomb(bits, pos)
    else:
        pos += 1
    return sar, pos


def _vui_timing(bits: str, pos: int) -> tuple[int, int]:
    """`(num_units_in_tick, time_scale)` of the VUI timing info at `pos`, or
    zeros when absent."""
    if bits[pos] == "1" and pos + 65 <= len(bits):  # timing_info_present_flag
        return int(bits[pos + 1 : pos + 33], 2), int(bits[pos + 33 : pos + 65], 2)
    return 0, 0


def _h264_frames(es: bytes) -> tuple[_H264Sps | None, int]:
    """`(first SPS, frames)` of an H.264 elementary stream, the frames being
    the primary coded pictures from the first I picture on (AE 2026 counts a
    stream cut mid-GOP from its first I picture)."""
    sps = None
    frames = 0
    seen_i = False
    for start, end in _nal_units(es):
        if end <= start:
            continue
        nal_type = es[start] & 0x1F
        if nal_type == 7 and sps is None:
            rbsp = es[start + 1 : end].replace(b"\x00\x00\x03", b"\x00\x00")
            sps = _h264_sps(rbsp)
        elif nal_type in (1, 5):
            head = es[start + 1 : start + 9].replace(b"\x00\x00\x03", b"\x00\x00")
            bits = "".join(f"{byte:08b}" for byte in head)
            first_mb, pos = _exp_golomb(bits, 0)
            if first_mb:
                continue  # another slice of the same picture
            slice_type, _ = _exp_golomb(bits, pos)
            if nal_type == 5 or slice_type % 5 == 2:
                seen_i = True
            if seen_i:
                frames += 1
    return sps, frames


class _HevcSps(NamedTuple):
    width: int
    height: int
    chroma_format: int
    bit_depth: int
    fps: float | None


def _hevc_profile_tier_level(bits: str, pos: int, sub_layers: int) -> int:
    """Skip `profile_tier_level(1, sub_layers)`: the position after it."""
    pos += 96  # the general profile (88 bits) and level
    present = []
    for _ in range(sub_layers):
        present.append((bits[pos] == "1", bits[pos + 1] == "1"))
        pos += 2
    if sub_layers:
        pos += 2 * (8 - sub_layers)  # reserved_zero_2bits
    for profile, level in present:
        pos += 88 * profile + 8 * level
    return pos


def _hevc_scaling_lists(bits: str, pos: int) -> int:
    """Skip `scaling_list_data()`: the position after it."""
    for size_id in range(4):
        for _ in range(0, 6, 3 if size_id == 3 else 1):
            if bits[pos] == "1":  # scaling_list_pred_mode_flag
                pos += 1
                coefs = min(64, 1 << (4 + (size_id << 1)))
                if size_id > 1:
                    _, pos = _exp_golomb(bits, pos)  # scaling_list_dc_coef_minus8
                for _ in range(coefs):
                    _, pos = _exp_golomb(bits, pos)  # scaling_list_delta_coef
            else:
                _, pos = _exp_golomb(bits, pos + 1)  # scaling_list_pred_matrix_id_delta
    return pos


def _hevc_short_term_ref_sets(bits: str, pos: int, count: int) -> int:
    """Skip the sequence parameter set's `st_ref_pic_set()` entries: the
    position after them. A set predicted from the previous one takes a flag
    per delta POC of that set, so every set's delta POCs are derived
    (negatives first, as the flags are indexed)."""
    sets: list[list[int]] = []
    for idx in range(count):
        inter = idx > 0 and bits[pos] == "1"  # inter_ref_pic_set_prediction_flag
        if idx:
            pos += 1
        if inter:
            ref = sets[-1]
            sign = bits[pos] == "1"  # delta_rps_sign
            delta_rps, pos = _exp_golomb(bits, pos + 1)  # abs_delta_rps_minus1
            delta_rps = (delta_rps + 1) * (-1 if sign else 1)
            used = []
            for _ in range(len(ref) + 1):
                use_delta = bits[pos] == "1"  # used_by_curr_pic_flag
                pos += 1
                if not use_delta:
                    use_delta = bits[pos] == "1"  # use_delta_flag
                    pos += 1
                used.append(use_delta)
            negatives = [d for d in ref if d < 0]
            positives = [d for d in ref if d > 0]
            candidates = (
                [
                    (positives[j] + delta_rps, len(negatives) + j)
                    for j in range(len(positives) - 1, -1, -1)
                ]
                + [(delta_rps, len(ref))]
                + [(negatives[j] + delta_rps, j) for j in range(len(negatives))]
            )
            s0 = [d for d, j in candidates if d < 0 and used[j]]
            s1 = [d for d, j in reversed(candidates) if d > 0 and used[j]]
            sets.append(s0 + s1)
            continue
        negatives_count, pos = _exp_golomb(bits, pos)
        positives_count, pos = _exp_golomb(bits, pos)
        deltas = []
        for step, n in ((-1, negatives_count), (1, positives_count)):
            poc = 0
            for _ in range(n):
                minus1, pos = _exp_golomb(bits, pos)  # delta_poc_s0/s1_minus1
                pos += 1  # used_by_curr_pic_s0/s1_flag
                poc += step * (minus1 + 1)
                deltas.append(poc)
        sets.append(deltas)
    return pos


def _hevc_sps(rbsp: bytes) -> _HevcSps:
    """Decode an H.265 sequence parameter set (NAL header excluded): the
    frame size inside the conformance window, field coding, bit depth, VUI
    sample aspect and timing."""
    bits = "".join(f"{byte:08b}" for byte in rbsp)
    sub_layers = int(bits[4:7], 2)  # sps_max_sub_layers_minus1
    pos = _hevc_profile_tier_level(bits, 8, sub_layers)
    _, pos = _exp_golomb(bits, pos)  # sps_seq_parameter_set_id
    chroma_format, pos = _exp_golomb(bits, pos)
    if chroma_format == 3:
        pos += 1  # separate_colour_plane_flag
    width, pos = _exp_golomb(bits, pos)
    height, pos = _exp_golomb(bits, pos)
    if bits[pos] == "1":  # conformance_window_flag
        pos += 1
        window = []
        for _ in range(4):
            value, pos = _exp_golomb(bits, pos)
            window.append(value)
        # AE scales a monochrome stream's window like 4:2:0's (twice the
        # offsets both ways), so its frame comes out smaller than coded.
        width -= (2 if chroma_format in (0, 1, 2) else 1) * (window[0] + window[1])
        height -= (2 if chroma_format in (0, 1) else 1) * (window[2] + window[3])
    else:
        pos += 1
    luma_minus8, pos = _exp_golomb(bits, pos)
    _, pos = _exp_golomb(bits, pos)  # bit_depth_chroma_minus8
    poc_bits, pos = _exp_golomb(bits, pos)  # log2_max_pic_order_cnt_lsb_minus4
    ordering_info = bits[pos] == "1"  # sps_sub_layer_ordering_info_present_flag
    pos += 1
    for _ in range(3 * (sub_layers + 1 if ordering_info else 1)):
        _, pos = _exp_golomb(bits, pos)
    for _ in range(6):  # coding and transform block sizes, hierarchy depths
        _, pos = _exp_golomb(bits, pos)
    if bits[pos] == "1":  # scaling_list_enabled_flag
        pos += 1
        if bits[pos] == "1":  # sps_scaling_list_data_present_flag
            pos = _hevc_scaling_lists(bits, pos + 1)
        else:
            pos += 1
    else:
        pos += 1
    pos += 2  # amp_enabled_flag, sample_adaptive_offset_enabled_flag
    if bits[pos] == "1":  # pcm_enabled_flag
        pos += 9  # the flag and the two PCM sample bit depths
        _, pos = _exp_golomb(bits, pos)
        _, pos = _exp_golomb(bits, pos)
        pos += 1  # pcm_loop_filter_disabled_flag
    else:
        pos += 1
    sets, pos = _exp_golomb(bits, pos)  # num_short_term_ref_pic_sets
    pos = _hevc_short_term_ref_sets(bits, pos, sets)
    if bits[pos] == "1":  # long_term_ref_pics_present_flag
        count, pos = _exp_golomb(bits, pos + 1)  # num_long_term_ref_pics_sps
        pos += count * (poc_bits + 5)  # lt_ref_pic_poc_lsb_sps + used flag
    else:
        pos += 1
    pos += 2  # sps_temporal_mvp_enabled_flag, strong_intra_smoothing_enabled_flag
    fps = None
    field_coded = False
    if bits[pos] == "1":  # vui_parameters_present_flag
        # The sample aspect is skipped: AE ignores it in an H.265 stream.
        _, pos = _vui_aspect_and_signal(bits, pos + 1)
        pos += 1  # neutral_chroma_indication_flag
        field_coded = bits[pos] == "1"  # field_seq_flag
        pos += 2  # with frame_field_info_present_flag
        if bits[pos] == "1":  # default_display_window_flag
            pos += 1
            for _ in range(4):
                _, pos = _exp_golomb(bits, pos)
        else:
            pos += 1
        units, scale = _vui_timing(bits, pos)
        if units and scale:
            # The tick of a field-coded stream is a field: AE reads such a
            # stream at half its VUI rate, every field picture one frame
            # (a rate taken from the timestamps instead is not halved).
            fps = scale / units / (2 if field_coded else 1)
    return _HevcSps(width, height, chroma_format, 8 + luma_minus8, fps)


_HEVC_SPS = 33


def _hevc_frames(es: bytes) -> tuple[_HevcSps | None, int]:
    """`(first SPS, frames)` of an H.265 elementary stream, the frames being
    the pictures from the first IRAP picture on (AE 2026 drops the pictures
    before it and keeps the RASL pictures of an opening CRA)."""
    sps = None
    frames = 0
    seen_irap = False
    for start, end in _nal_units(es):
        if end - start < 3:
            continue
        nal_type = es[start] >> 1 & 0x3F
        if nal_type == _HEVC_SPS and sps is None:
            sps = _hevc_sps(es[start + 2 : end].replace(b"\x00\x00\x03", b"\x00\x00"))
        elif nal_type < 32 and es[start + 2] & 0x80:  # first_slice_segment_in_pic_flag
            if 16 <= nal_type <= 23:
                seen_irap = True
            if seen_irap:
                frames += 1
    return sps, frames


class _Mpeg2Sequence(NamedTuple):
    width: int
    height: int
    aspect_code: int
    fps: float
    """The rate before AE's 3-decimal rounding."""
    interlaced: bool
    rate_divisor: int
    """`frame_rate_extension_d` + 1 (1 without an extension)."""


def _mpeg2_sequence(es: bytes) -> _Mpeg2Sequence:
    """The sequence header (and extensions) of an MPEG-1/2 elementary stream:
    the display size when a display extension names a smaller one, the frame
    rate, and whether the pictures are interlaced (a non-progressive sequence
    whose first picture is not a progressive frame)."""
    seq = es.find(b"\x00\x00\x01\xb3")
    if seq < 0 or seq + 12 > len(es):
        raise ValueError("Not a valid MPEG video stream (no sequence header)")
    val = struct.unpack_from(">I", es, seq + 4)[0]
    width = (val >> 20) & 0xFFF
    height = (val >> 8) & 0xFFF
    fps = _MPEG2_RATES.get(val & 0xF, 0.0)
    rate_divisor = 1
    progressive = True
    first_picture = es.find(b"\x00\x00\x01\x00", seq)
    end = len(es) if first_picture < 0 else first_picture
    pos = es.find(b"\x00\x00\x01\xb5", seq, end)
    while pos >= 0 and pos + 10 <= len(es):
        ext = es[pos + 4 : pos + 12]
        if ext[0] >> 4 == 1:  # sequence_extension
            progressive = bool(ext[1] & 0x08)
            width += ((ext[1] & 0x01) << 1 | ext[2] >> 7) << 12
            height += ((ext[2] >> 5) & 0x3) << 12
            rate_divisor = (ext[5] & 0x1F) + 1
            fps *= (((ext[5] >> 5) & 0x3) + 1) / rate_divisor
        elif ext[0] >> 4 == 2:  # sequence_display_extension
            at = 4 if ext[0] & 0x01 else 1
            display_w = ext[at] << 6 | ext[at + 1] >> 2
            display_h = (ext[at + 1] & 0x01) << 13 | ext[at + 2] << 5 | ext[at + 3] >> 3
            if 0 < display_w < width:
                width = display_w
            if 0 < display_h < height:
                height = display_h
        pos = es.find(b"\x00\x00\x01\xb5", pos + 4, end)
    interlaced = False
    if not progressive and first_picture >= 0:
        coding = es.find(b"\x00\x00\x01\xb5", first_picture)
        if coding >= 0 and coding + 9 <= len(es) and es[coding + 4] >> 4 == 8:
            interlaced = not es[coding + 8] & 0x80  # progressive_frame
    return _Mpeg2Sequence(
        width, height, (val >> 4) & 0xF, fps, interlaced, rate_divisor
    )


def _mpeg2_frames(es: bytes) -> int:
    """Pictures from the first I picture on, in coded order, less the B
    pictures that follow it but display before it (an open GOP's leading
    pictures, which need the missing previous GOP): what AE 2026 reports for
    a stream cut mid-GOP once its media index is complete."""
    frames = 0
    first_i = None
    leading = False
    pos = es.find(b"\x00\x00\x01\x00")
    while pos >= 0:
        if pos + 6 <= len(es):
            reference = es[pos + 4] << 2 | es[pos + 5] >> 6
            coding = (es[pos + 5] >> 3) & 0x7
            if first_i is None:
                if coding == 1:
                    first_i = reference
                    leading = True
                    frames += 1
            elif leading and coding == 3 and reference < first_i:
                pass  # displays before the first I picture: undecodable
            else:
                leading = False
                frames += 1
        pos = es.find(b"\x00\x00\x01\x00", pos + 4)
    return frames


def _mpeg2_pixel_aspect(code: int, width: int, height: int) -> tuple[int, int]:
    """AE's pixel aspect for an MPEG-1/2 `aspect_ratio_information` in a
    transport or MPEG-2 program stream: the display aspect over the frame's,
    reduced, with the D1/DV presets at the D1 frame sizes (720x480 4:3 ->
    10/11, 16:9 -> 40/33; 720x576 -> 768/702, 1024/702; AE 2026)."""
    dar = _MPEG_DISPLAY_ASPECT.get(code)
    if dar is None or width <= 0 or height <= 0:
        return 1, 1
    if (width, height) == (720, 480) and code in (2, 3):
        return _DV_NTSC_ASPECT[code == 3]
    return _d1_pixel_aspect(dar * height / width, width, height)


def _mpeg1_pixel_aspect(code: int, width: int, height: int) -> tuple[int, int]:
    """AE's pixel aspect for an MPEG-1 system stream: the presets and square
    pixels of `_mpeg2_pixel_aspect` as fractions, any other aspect rounded
    to 4 decimals over 10000 (AE 2026: 704x576 4:3 -> 10909/10000, 720x576
    2.21:1 -> 17680/10000, 1440x1080 16:9 -> 4/3)."""
    terms = _mpeg2_pixel_aspect(code, width, height)
    if terms in _MPEG1_ASPECTS:
        return terms
    return round(_MPEG_DISPLAY_ASPECT[code] * height / width * 10000), 10000


def _mpeg2_gop_timecode(es: bytes, fps: float) -> tuple[int, bool]:
    """`(start frames, drop frame)` from the first GOP header's time code, as
    AE's MPEG-1 system stream import stores them: the time code counted at
    the integer rate (drop-frame skipping two frames every minute but the
    tenth), or AE's default 0 and drop-frame when the time code is zero
    (AE 2026; transport and MPEG-2 program streams ignore the time code)."""
    gop = es.find(b"\x00\x00\x01\xb8")
    if gop < 0 or gop + 8 > len(es):
        return 0, True
    g = es[gop + 4 : gop + 8]
    drop = bool(g[0] & 0x80)
    minutes = ((g[0] >> 2) & 0x1F) * 60 + ((g[0] & 0x3) << 4 | g[1] >> 4)
    seconds = (g[1] & 0x7) << 3 | g[2] >> 5
    pictures = (g[2] & 0x1F) << 1 | g[3] >> 7
    frames = (minutes * 60 + seconds) * round(fps) + pictures
    if drop:
        frames -= 2 * (minutes - minutes // 10)
    return (frames, drop) if frames else (0, True)


def _mpeg2_field_label(interlaced: bool, audio_kind: str, channels: int) -> bool:
    """Whether AE tags MPEG-2 pictures of a transport or MPEG-2 program
    stream with the field label: interlaced ones always, progressive ones
    without audio or with stereo MPEG audio, but not with mono MPEG audio or
    AC-3 (AE 2026; the reason for the audio dependence is not known)."""
    return (
        interlaced or not audio_kind or (audio_kind in ("mpa", "aac") and channels == 2)
    )


def _default_field_order(width: int, height: int, fps: float) -> int:
    """The field order AE's default interpretation rules give progressive
    footage by frame size and rate: 720x480 at 29.97 and 720x576 at 25 fps
    lower field first, 1440x1080 at 25 or 29.97 fps upper, else none (AE
    2026: H.264 transport streams and MPEG-1 system streams)."""
    size = (width, height)
    if (size, fps) in (((720, 480), 29.97), ((720, 576), 25.0)):
        return 2
    if size == (1440, 1080) and fps in (25.0, 29.97):
        return 1
    return 0


def _h264_field_order(sps: _H264Sps, fps: float) -> int:
    """The field order AE gives H.264 footage: interlaced coding is upper
    field first at 1080 lines and lower first below; progressive coding
    follows `_default_field_order` (AE 2026)."""
    if sps.interlaced:
        return 1 if sps.height == 1080 else 2
    return _default_field_order(sps.width, sps.height, fps)


def _pts_frame_rate(stamps: list[int]) -> float:
    """The frame rate AE takes from the presentation timestamps of a stream
    whose VUI states no timing: the median PES-to-PES step."""
    stamps.sort()
    deltas = sorted(b - a for a, b in zip(stamps, stamps[1:]) if b > a)
    if not deltas:
        raise ValueError("The H.264/H.265 stream states no frame rate")
    return 90000 / deltas[len(deltas) // 2]


def _audio_format(kind: str, data: bytes) -> tuple[float, int]:
    """`(sample rate, channels)` from the first frame header in `data` of an
    MPEG audio (`"mpa"`), ADTS AAC (`"aac"`), AC-3 (`"ac3"`) or Blu-ray LPCM
    (`"lpcm"`) stream, as AE records them: the stream's own rate and up to
    two channels (LPCM always two); `(48000, 2)` without a readable header
    (AE 2026)."""
    n = len(data)
    if kind == "aac":
        for pos in range(n - 6):
            if _is_adts_header(data, pos, n):
                sr_i = (data[pos + 2] >> 2) & 0xF
                config = (data[pos + 2] & 0x1) << 2 | data[pos + 3] >> 6
                return float(_AAC_SR[sr_i]), 1 if config == 1 else 2
    elif kind == "mpa":
        for pos in range(n - 3):
            header = struct.unpack_from(">I", data, pos)[0]
            version = (header >> 19) & 0x3
            sr_i = (header >> 10) & 0x3
            if header >> 21 == 0x7FF and version != 1 and sr_i != 3:
                return float(_MP3_SR[version][sr_i]), 1 if (
                    header >> 6
                ) & 0x3 == 3 else 2
    elif kind == "ac3":
        pos = data.find(b"\x0b\x77")
        if pos >= 0 and pos + 7 <= n and data[pos + 4] >> 6 < 3:
            rate = (48000.0, 44100.0, 32000.0)[data[pos + 4] >> 6]
            return rate, 1 if data[pos + 6] >> 5 == 1 else 2
    elif kind == "lpcm" and n >= 4:
        return _LPCM_RATES.get(data[2] & 0xF, 48000.0), 2
    return 48000.0, 2


def _ts_audio_samples(es: bytes, kind: str) -> tuple[int, float, int]:
    """`(samples, sample rate, channels)` of an ADTS AAC, MPEG-1 layer II,
    AC-3 or Blu-ray LPCM elementary stream: the audio AE records for a
    transport stream without video, frame by frame."""
    n = len(es)
    pos = samples = 0
    if kind == "aac":
        while pos + 7 <= n:
            if _is_adts_header(es, pos, n):
                samples += 1024
                pos += _adts_frame_len(es, pos)
            else:
                pos += 1
    elif kind == "mpa":
        while pos + 4 <= n:
            header = struct.unpack_from(">I", es, pos)[0]
            size = 0
            if header >> 21 == 0x7FF and (header >> 17) & 0x3 == 2:  # layer II
                kbps = _MP2_BITRATES[(header >> 12) & 0xF]
                sr = (44100, 48000, 32000, 0)[(header >> 10) & 0x3]
                if kbps and sr:
                    size = 144000 * kbps // sr + ((header >> 9) & 0x1)
            if size:
                samples += 1152
                pos += size
            else:
                pos += 1
    elif kind == "lpcm":
        # Blu-ray LPCM: each PES payload is a 4-byte header (payload size,
        # channel assignment, rate, depth) and the samples, mono and
        # 3-channel layouts padded to an even slot count.
        while pos + 4 <= n:
            size = es[pos] << 8 | es[pos + 1]
            channels = _LPCM_CHANNELS.get(es[pos + 2] >> 4, 2)
            slots = channels + channels % 2
            samples += size // (slots * (2, 2, 3, 3)[es[pos + 3] >> 6])
            pos += 4 + size
    elif kind == "ac3":
        while pos + 5 <= n:
            size = 0
            if es[pos : pos + 2] == b"\x0b\x77":
                fscod, code = es[pos + 4] >> 6, es[pos + 4] & 0x3F
                if fscod < 3 and code >> 1 < len(_AC3_BITRATES):
                    kbps = _AC3_BITRATES[code >> 1]
                    words = (2 * kbps, kbps * 96000 // 44100 + (code & 1), 3 * kbps)[
                        fscod
                    ]
                    size = 2 * words
            if size:
                samples += 1536
                pos += size
            else:
                pos += 1
    else:
        raise ValueError(
            f"audio-only transport stream with {kind} audio is not supported"
        )
    sample_rate, channels = _audio_format(kind, es)
    return samples, sample_rate, channels


def _ts_sniff_audio(data: bytes) -> str:
    """The coding of a private stream from its first frame: AE measures an
    AC-3, AAC, MPEG audio or Blu-ray LPCM payload even without the PMT
    descriptor that should announce it (AE 2026); `""` for anything else."""
    n = len(data)
    if data[:2] == b"\x0b\x77":
        return "ac3"
    if any(_is_adts_header(data, pos, n) for pos in range(min(n - 6, 16))):
        return "aac"
    for pos in range(min(n - 3, 16)):
        header = struct.unpack_from(">I", data, pos)[0]
        if header >> 21 == 0x7FF and (header >> 19) & 0x3 != 1 and (header >> 17) & 0x3:
            return "mpa"
    if n >= 4 and data[2] >> 4 in _LPCM_CHANNELS and data[2] & 0xF in _LPCM_RATES:
        return "lpcm"
    return ""


def _ts_audio_streams(
    fp: IO[bytes], size: int, offset: int, candidates: tuple[_TsStream, ...]
) -> list[_TsStream]:
    """The program's audio streams in PMT order, a private stream without an
    audio descriptor sniffed from its first frame. A private LPCM stream
    counts only beside another audio stream: alone, AE refuses the file."""
    streams = []
    for stream in candidates:
        kind = stream.kind or _ts_sniff_audio(
            _ts_first_pes(fp, size, offset, stream.pid)
        )
        if kind:
            streams.append(stream._replace(kind=kind))
    if all(s.stream_type == 0x06 and s.kind == "lpcm" for s in streams):
        return []
    return streams


def _ts_audio_pick(audio: list[_TsStream]) -> _TsStream:
    """The audio stream AE measures and records when a program carries
    several: the first MPEG audio one, else the first other one (AE 2026)."""
    for stream in audio:
        if stream.kind in ("mpa", "aac"):
            return stream
    return audio[0]


def _ts_first_pes(fp: IO[bytes], size: int, offset: int, pid: int) -> bytes:
    """The start of `pid`'s first PES payload: enough for a frame header."""
    out = bytearray()
    started = False
    for packet_pid, start, payload in _ts_packets(fp, size, offset):
        if packet_pid != pid or not payload:
            continue
        if start:
            if started:
                break
            started = True
            payload = payload[_pes_payload_start(payload, 0, len(payload)) :]
        if started:
            out += payload
            if len(out) >= 64:
                break
    return bytes(out)


def _probe_mpegts(fp: IO[bytes]) -> MediaInfo:
    # Like a program stream, a transport stream carries no duration: AE
    # counts the pictures, so the whole file is walked (in blocks).
    size, offset = _ts_packet_layout(fp.read(192 * 4))
    program = _ts_program(fp, size, offset)
    streams = _ts_audio_streams(fp, size, offset, program.audio)
    has_audio = bool(streams)
    if program.video is None:
        if not has_audio:
            raise ValueError("The transport stream carries no video or audio")
        audio = _ts_audio_pick(streams)
        es, _ = _ts_elementary_stream(fp, size, offset, audio.pid)
        samples, audio_sample_rate, audio_channels = _ts_audio_samples(es, audio.kind)
        return MediaInfo(
            duration=samples / audio_sample_rate,
            frames=samples,
            has_audio=True,
            audio_sample_rate=audio_sample_rate,
            audio_channels=audio_channels,
        )
    audio_kind = ""
    audio_sample_rate = 0.0
    audio_channels = 0
    if has_audio:
        audio = _ts_audio_pick(streams)
        audio_kind = audio.kind
        audio_sample_rate, audio_channels = _audio_format(
            audio_kind, _ts_first_pes(fp, size, offset, audio.pid)
        )
        if audio_kind == "ac3":
            audio_channels = 2  # next to video AE records AC-3 as stereo, mono too
    if program.video.stream_type == _TS_MPEG4_VIDEO:
        raise ValueError("MPEG-4 part 2 video in a transport stream is not supported")
    es, stamps = _ts_elementary_stream(fp, size, offset, program.video.pid)
    bits = 8
    if program.video.stream_type in (_TS_AVC_VIDEO, _TS_HEVC_VIDEO):
        sps: _H264Sps | _HevcSps | None
        if program.video.stream_type == _TS_AVC_VIDEO:
            sps, frames = _h264_frames(es)
        else:
            sps, frames = _hevc_frames(es)
        if sps is None:
            raise ValueError(
                "Not a valid H.264/H.265 stream (no sequence parameter set)"
            )
        width, height = sps.width, sps.height
        if width <= 0 or height <= 0:
            # AE 2026 refuses it, "The source compression type is not
            # supported".
            raise ValueError(
                f"Not a valid H.264/H.265 stream ({width} x {height} pictures)"
            )
        bits = sps.bit_depth
        fps = sps.fps if sps.fps is not None else _pts_frame_rate(stamps)
        if isinstance(sps, _HevcSps):
            # AE gives every H.265 stream square pixels and never separates
            # its fields by the coding: the size rules apply to the rate.
            # Only 10-bit 4:2:0 and 4:2:2 import at 16 bpc; 4:4:4, monochrome
            # and 12-bit streams import at 8.
            if bits != 10 or sps.chroma_format not in (1, 2):
                bits = 8
            fps = round(fps, 3)  # AE stores the 3-decimal rate (23.976, 29.97)
            aspect = Fraction(1)
            field_order = _default_field_order(width, height, fps)
        else:
            fps = round(fps, 3)
            aspect = Fraction(*sps.sar) if sps.sar and sps.sar[1] else Fraction(1)
            field_order = _h264_field_order(sps, fps)
        terms = _d1_pixel_aspect(aspect, width, height)
        labelled = field_order != 0
    else:
        sequence = _mpeg2_sequence(es)
        width, height = sequence.width, sequence.height
        fps = round(sequence.fps, 3)
        if not fps:
            raise ValueError("The MPEG video stream states no frame rate")
        frames = _mpeg2_frames(es)
        terms = _mpeg2_pixel_aspect(sequence.aspect_code, width, height)
        field_order = 1 if sequence.interlaced else 0
        labelled = _mpeg2_field_label(sequence.interlaced, audio_kind, audio_channels)
    return MediaInfo(
        width=width,
        height=height,
        duration=frames / fps if fps else 0.0,
        frames=frames,
        frame_rate=fps,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate,
        pixel_aspect=terms[0] / terms[1],
        bit_depth=bits,
        depth=_color_depth(False, 8 if bits <= 8 else 16),
        audio_channels=audio_channels,
        field_order=field_order,
        field_label=labelled,
        pixel_aspect_terms=terms,
    )


_PARSERS: dict[str, Callable[[IO[bytes]], MediaInfo]] = {
    ".png": _probe_png,
    ".mxf": _probe_mxf,
    ".ts": _probe_mpegts,
    ".m2t": _probe_mpegts,
    ".m2ts": _probe_mpegts,
    ".mts": _probe_mpegts,
    ".mov": _probe_mov,
    ".m4v": _probe_mov,
    ".mp4": _probe_mp4,
    ".m4a": _probe_mov,
    ".fbx": _probe_fbx,
    ".txt": _probe_data,
    ".csv": _probe_data,
    ".json": _probe_data,
    ".mgjson": _probe_mgjson,
    ".mp3": _probe_mp3,
    ".aac": _probe_aac,
    ".swf": _probe_swf,
    ".mpeg": _probe_mpeg,
    ".mpg": _probe_mpeg,
    ".hdr": _probe_hdr,
    ".crw": _probe_crw,
    ".ai": _probe_text,
    ".eps": _probe_text,
    ".pdf": _probe_text,
    ".wmv": _probe_wmv,
    ".aiff": _probe_aiff,
    ".aif": _probe_aiff,
    ".wav": _probe_wav,
    ".exr": _probe_exr,
    ".tif": _probe_tiff,
    ".tiff": _probe_tiff,
    ".jpg": _probe_jpeg,
    ".jpeg": _probe_jpeg,
    ".tga": _probe_tga,
    ".bmp": _probe_bmp,
    ".gif": _probe_gif,
    ".psd": _probe_psd,
    ".psb": _probe_psd,
    ".dpx": _probe_dpx_cineon,
    ".cin": _probe_dpx_cineon,
    ".heic": _probe_heif,
    ".heif": _probe_heif,
}
