#!/usr/bin/env python3
"""RamDron Metadata Cleaner (media-metadata-cleaner).

Removes the hidden data that photos and videos carry before you post them: GPS position, date and time,
camera make, model and serial number, editing software, author, comments and telemetry tracks.

  metadata_cleaner.py check  FILES_OR_FOLDERS...        what each file carries (names only, never the values)
  metadata_cleaner.py clean  FILES_OR_FOLDERS... [-o DIR] [--keep-names]
  metadata_cleaner.py verify FILES_OR_FOLDERS...        exit code 1 if anything private is left or a file could not be checked
  metadata_cleaner.py --licenses                        licenses of the software inside the .exe

Dragging files onto the .exe runs `clean`. The originals are never modified.

- JPEG: the metadata blocks are removed and the image data is copied byte for byte (no quality loss).
- PNG: text, date and EXIF chunks are removed; the image data is copied as is.
- HEIC, WEBP and TIFF: saved as a new JPEG at quality 95 (these formats carry metadata in many places).
  HEIC needs the pillow-heif package; the .exe does not include it.
- Video: ffmpeg copies the video and audio streams without re-encoding and drops metadata, chapters,
  cover images and data tracks (GPS and telemetry). ffmpeg must be installed and in PATH.

Nothing is uploaded anywhere. MIT License, (c) 2026 Ramon Ramirez Calderon (RamDron). https://ramdron.com
"""
import argparse
import io
import json
import locale
import os
import re
import struct
import subprocess
import sys
import warnings

__version__ = "0.1.1"

LANG = "en"


def T(es, en):
    return es if LANG == "es" else en


def say(es, en=None):
    print(T(es, en if en is not None else es), flush=True)


PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff"}
VIDEO = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".3gp"}
# Files that cameras write next to a video. DJI .SRT subtitles carry the GPS position of every frame.
SIDE = {".srt": ("trae datos de vuelo y a veces GPS", "carries flight data and often GPS"),
        ".lrf": ("es una copia del video con los mismos datos", "is a low-res copy of the video with the same data"),
        ".thm": ("es una miniatura con metadatos", "is a thumbnail with metadata"),
        ".trinf": ("es el respaldo interno de DJI", "is DJI's internal recovery file")}
NEUTRAL_TIME = 1600000000  # 2020-09-13: file dates on disk are set to this, not to the shooting date

# EXIF tags that say when, where or with what device a photo was taken
EXIF_PRIVATE = {0x8825: ("GPS", "GPS"), 0x0132: ("fecha", "date"), 0x9003: ("fecha original", "original date"),
                0x9004: ("fecha digitalizada", "digitized date"), 0x010F: ("marca de cámara", "camera make"),
                0x0110: ("modelo de cámara", "camera model"), 0xA431: ("número de serie", "serial number"),
                0xA435: ("serie del lente", "lens serial"), 0xA434: ("modelo del lente", "lens model"),
                0x013B: ("autor", "artist"), 0x8298: ("copyright", "copyright"),
                0xA420: ("id único de imagen", "unique image id"), 0x9010: ("zona horaria", "time zone"),
                0x0131: ("programa", "software"), 0x927C: ("notas del fabricante", "maker notes"),
                0x9286: ("comentario", "user comment"), 0x010E: ("descripción", "image description"),
                0xA430: ("dueño de la cámara", "camera owner"), 0x013C: ("equipo", "host computer"),
                0xA433: ("marca del lente", "lens make"), 0x9011: ("zona horaria", "time zone"),
                0x9012: ("zona horaria", "time zone"), 0x9C9B: ("título", "title"), 0x9C9C: ("comentario", "comment"),
                0x9C9D: ("autor", "artist"), 0x9C9E: ("palabras clave", "keywords"), 0x9C9F: ("asunto", "subject"),
                0x83BB: ("IPTC (autor, lugar, textos)", "IPTC (author, place, captions)"),
                0x8649: ("datos de Photoshop / IPTC", "Photoshop / IPTC data"),
                0x02BC: ("XMP (puede traer fecha y ubicación)", "XMP (may carry date and location)")}
# Tags that only describe how to show the image. Anything that is in neither list is reported as "other EXIF data".
EXIF_HARMLESS = {0x00FE, 0x00FF, 0x0100, 0x0101, 0x0102, 0x0103, 0x0106, 0x010A, 0x0111, 0x0112, 0x0115, 0x0116, 0x0117,
                 0x0118, 0x0119, 0x011A, 0x011B, 0x011C, 0x0128, 0x012D, 0x013D, 0x013E, 0x013F, 0x0140, 0x0142, 0x0143,
                 0x0144, 0x0145, 0x0152, 0x0153, 0x015B, 0x0211, 0x0212, 0x0213, 0x0214, 0x8769, 0xA005, 0x8773,
                 0x9000, 0x9101, 0xA000, 0xA001, 0xA002, 0xA003}
# Video tags that say nothing about the person, the place or the camera. Any other tag is reported.
VIDEO_TAGS_OK = {"major_brand", "minor_version", "compatible_brands", "language", "vendor_id", "duration"}
VIDEO_HANDLERS_OK = {"", "videohandler", "soundhandler"}
MP4_LIKE = {".mp4", ".mov", ".m4v", ".3gp"}
AVCHD_DATE = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66") + b"MDPM"  # date (and GPS) inside the H.264 stream
SYSTEM_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
DATE_IN_NAME = re.compile(r"(19|20)\d{2}[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])")


class CleanError(Exception):
    pass


class NotChecked(CleanError):
    """The program cannot tell whether this file carries private data."""


# ----------------------------------------------------------------------------- tools

def ext(p):
    return os.path.splitext(p)[1].lower()


def find_exe(name):
    """Executable from the folders in PATH only. On Windows shutil.which() looks in the current folder first,
    so a fake ffmpeg.exe sitting next to the photos (or in Downloads) would be executed."""
    if os.name == "nt":
        name += ".exe"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not os.path.isabs(folder):
            continue
        cand = os.path.join(folder, name)
        if os.path.isfile(cand):
            return cand
    return None


def no_window():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def ffprobe(p):
    exe = find_exe("ffprobe")
    if not exe:
        raise CleanError(T("falta ffprobe (viene con ffmpeg): instálalo y agrégalo al PATH",
                           "ffprobe is missing (it comes with ffmpeg): install it and add it to PATH"))
    r = subprocess.run([exe, "-v", "error", "-show_format", "-show_streams", "-show_chapters", "-of", "json", p],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=no_window())
    d = json.loads(r.stdout or "{}")
    if r.returncode != 0 or not d.get("streams"):
        raise CleanError(T("video dañado o ilegible", "damaged or unreadable video"))
    return d


def pil():
    try:
        from PIL import Image, ImageOps
        warnings.filterwarnings("ignore", module="PIL")  # damaged MPO previews: we drop them anyway
    except ImportError:
        raise CleanError(T("falta Pillow: pip install pillow", "Pillow is missing: pip install pillow"))
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    return Image, ImageOps


# ----------------------------------------------------------------------------- JPEG (lossless)

def jpeg_segments(data):
    """Yield (marker, start, end) for every segment of the main image, ("scan", start, end) for the compressed data
    between them and, last, ("end", start, end) for the EOI marker. Whatever comes after that EOI (DJI/Samsung preview
    images, MPF data, appended files) is not part of the image and carries its own metadata."""
    if data[:2] != b"\xff\xd8":
        raise CleanError(T("no es un JPEG válido", "not a valid JPEG"))
    cut = CleanError(T("JPEG cortado (sin final)", "truncated JPEG (no end marker)"))
    i, size = 2, len(data)
    while True:
        while i + 1 < size and data[i] == 0xFF and data[i + 1] == 0xFF:  # fill bytes
            i += 1
        if i + 1 >= size:
            raise cut
        if data[i] != 0xFF:
            raise CleanError(T("JPEG dañado", "damaged JPEG"))
        m = data[i + 1]
        if m == 0xD9:
            yield "end", i, i + 2
            return
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        if i + 4 > size:
            raise cut
        end = i + 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
        if end < i + 4:
            raise CleanError(T("JPEG dañado", "damaged JPEG"))
        if end > size:
            raise cut
        yield m, i, end
        i = end
        if m == 0xDA:  # compressed data: goes on until a marker that is not a stuffed 00, a fill FF or a restart
            j = i
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= size:
                    raise cut
                if data[j + 1] == 0 or 0xD0 <= data[j + 1] <= 0xD7:
                    j += 2
                elif data[j + 1] == 0xFF:
                    j += 1
                else:
                    break
            yield "scan", i, j
            i = j


def jpeg_orientation(data):
    Image, _ = pil()
    with Image.open(io.BytesIO(data)) as im:
        return im.getexif().get(0x0112, 1)


def is_adobe(body):
    return body[:5] == b"Adobe" and len(body) == 12


def clean_jpeg(src, dst):
    with open(src, "rb") as f:
        data = f.read()
    orient = jpeg_orientation(data)
    out = bytearray(b"\xff\xd8")
    wrote_app0 = False
    for m, a, b in jpeg_segments(data):
        if m in ("scan", "end"):
            out += data[a:b]
            continue
        body = data[a + 4:b]
        if m == 0xE0:  # APP0: keep a plain JFIF header without thumbnail
            if body[:5] == b"JFIF\x00" and not wrote_app0:
                jfif = body[:14] if len(body) >= 14 else body.ljust(14, b"\x00")
                jfif = jfif[:12] + b"\x00\x00"  # no embedded thumbnail
                out += b"\xff\xe0" + struct.pack(">H", len(jfif) + 2) + jfif
                wrote_app0 = True
            continue
        if m == 0xE2:  # APP2: keep the color profile only (drops MPF / FlashPix)
            if body.startswith(b"ICC_PROFILE\x00"):
                out += data[a:b]
            continue
        if m == 0xEE:  # APP14 Adobe: color transform, needed to show CMYK/RGB correctly
            if is_adobe(body):
                out += data[a:b]
            continue
        if 0xE0 <= m <= 0xEF or m == 0xFE:  # APP1 (EXIF, XMP), APP3-15, COM: dropped
            continue
        out += data[a:b]  # quantization, Huffman tables, frame header, restart interval, scan header
    if orient != 1:
        out = insert_orientation(bytes(out), orient)
    with open(dst, "wb") as f:
        f.write(out)


def insert_orientation(data, orient):
    """Add a minimal EXIF block with only the rotation, so the photo is not shown sideways."""
    Image, _ = pil()
    ex = Image.Exif()
    ex[0x0112] = orient
    payload = b"Exif\x00\x00" + ex.tobytes()
    seg = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    pos = 2
    if data[2:4] == b"\xff\xe0":
        pos = 4 + struct.unpack(">H", data[4:6])[0]
    return data[:pos] + seg + data[pos:]


# ----------------------------------------------------------------------------- PNG (lossless)

PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"pHYs",
            b"bKGD", b"acTL", b"fcTL", b"fdAT", b"cICP", b"mDCV", b"cLLI"}


def png_chunks(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise CleanError(T("no es un PNG válido", "not a valid PNG"))
    i = 8
    while i + 12 <= len(data):
        ln = struct.unpack(">I", data[i:i + 4])[0]
        typ = data[i + 4:i + 8]
        if i + 12 + ln > len(data):
            break
        yield typ, i, i + 12 + ln
        i += 12 + ln
        if typ == b"IEND":
            return
    raise CleanError(T("PNG cortado (sin final)", "truncated PNG (no end chunk)"))


def clean_png(src, dst):
    with open(src, "rb") as f:
        data = f.read()
    out = bytearray(data[:8])
    for typ, a, b in png_chunks(data):
        if typ in PNG_KEEP:
            out += data[a:b]
    with open(dst, "wb") as f:
        f.write(out)


# ----------------------------------------------------------------------------- other photos (re-encode)

def open_photo(p):
    Image, _ = pil()
    try:
        return Image.open(p)
    except Exception:
        if ext(p) not in (".heic", ".heif"):
            raise CleanError(T("no pude abrir la foto: está dañada o no es de ese tipo",
                               "could not open the photo: it is damaged or not of that type"))
        if "pillow_heif" in sys.modules:
            raise CleanError(T("no pude abrir la foto HEIC: está dañada", "could not open the HEIC photo: it is damaged"))
        if getattr(sys, "frozen", False):
            raise CleanError(T("este programa no abre HEIC: guárdala como JPEG o usa la versión de Python con pillow-heif",
                               "this program does not open HEIC: save it as JPEG or use the Python version with pillow-heif"))
        raise CleanError(T("para HEIC hace falta: pip install pillow-heif", "HEIC needs: pip install pillow-heif"))


def clean_reencode(src, dst):
    _, ImageOps = pil()
    with open_photo(src) as im:
        im = ImageOps.exif_transpose(im)
        icc = im.info.get("icc_profile")
        im = im.convert("RGB")
        im.info = {}
        im.save(dst, "JPEG", quality=95, subsampling=0, optimize=True, icc_profile=icc)


# ----------------------------------------------------------------------------- video

# What ffmpeg says, while still ending well, when the original is incomplete or its image data is damaged
INCOMPLETE = ("partial file", "ended prematurely", "Invalid NAL unit size")


def clean_video(src, dst):
    """Returns True if the original is cut or damaged and the copy only has what could be read."""
    exe = find_exe("ffmpeg")
    if not exe:
        raise CleanError(T("para videos hace falta ffmpeg: instálalo y agrégalo al PATH",
                           "videos need ffmpeg: install it and add it to PATH"))
    cmd = [exe, "-v", "error", "-y", "-nostdin", "-i", src,
           "-map", "0:V", "-map", "0:a?",            # video without cover images, audio if any; no data tracks
           "-c", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
           "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]
    if ext(dst) in (".mp4", ".mov", ".m4v"):
        cmd += ["-movflags", "+faststart"]
    r = subprocess.run(cmd + [dst], capture_output=True, creationflags=no_window())
    err = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0:
        if "moov atom not found" in err or "Invalid data found" in err:
            raise CleanError(T("video dañado o ilegible", "damaged or unreadable video"))
        for path in (src, dst):  # the full path carries the name of the user
            err = err.replace(path, os.path.basename(path))
        lines = [re.sub(r"^(\[[^\]]* @ [^\]]*\] *)+", "", x).strip() for x in err.splitlines()]
        raise CleanError("ffmpeg: " + " ".join(x for x in lines if x)[:200])
    return any(x in err for x in INCOMPLETE)


# ----------------------------------------------------------------------------- checking

# The rule for photos and videos: everything that is not known to be harmless is reported. A file that cannot be read
# to the end, or whose type is not understood, raises CleanError: it is never reported as having no private data.

XMP = ("XMP (puede traer fecha y ubicación)", "XMP (may carry date and location)")
EXTRA_END = ("imagen o datos extra al final", "extra image or data at the end")


def block_name(raw):
    """Printable name of a data block taken from the file."""
    return "".join(c if c.isprintable() else "?" for c in raw.decode("latin-1"))[:40]


def private_in_tags(tags):
    found = [T(*names) for tag, names in EXIF_PRIVATE.items() if tag in tags]
    if any(t not in EXIF_PRIVATE and t not in EXIF_HARMLESS for t in tags):
        found.append(T("otros datos EXIF", "other EXIF data"))
    return found


def private_in_exif(im):
    """(names of the private data, number of tags read) of an open image."""
    from PIL import ExifTags
    ex = im.getexif()
    tags = dict(ex)
    for sub in (0x8769, 0xA005):
        if sub in ex:
            tags.update(ex.get_ifd(sub))
    found = private_in_tags(tags)
    if im.format != "TIFF" and ex.get_ifd(ExifTags.IFD.IFD1):
        found.append(T("miniatura", "thumbnail"))
    return found, len(tags)


def private_in_jpeg(p):
    with open(p, "rb") as f:
        data = f.read()
    found, exif_blocks = [], 0
    for m, a, b in jpeg_segments(data):
        if m == "scan":
            continue
        if m == "end":
            if data[b:].strip(b"\x00"):
                found.append(T(*EXTRA_END))
            continue
        body = data[a + 4:b]
        if m == 0xE0:
            if body[:5] != b"JFIF\x00":
                found.append(T("miniatura", "thumbnail") if body[:5] == b"JFXX\x00" else T("otro bloque (APP0)", "other block (APP0)"))
            elif len(body) > 14 or body[12:14].strip(b"\x00"):
                found.append(T("miniatura", "thumbnail"))
        elif m == 0xE1 and body.startswith(b"Exif\x00"):
            exif_blocks += 1
        elif m == 0xE1 and body.startswith((b"http://ns.adobe.com/", b"XMP\x00")):
            found.append(T(*XMP))
        elif m == 0xE2 and body.startswith(b"ICC_PROFILE\x00"):
            pass
        elif m == 0xE2 and body.startswith(b"MPF\x00"):
            found.append(T("vista previa extra (MPF)", "extra preview image (MPF)"))
        elif m == 0xED:
            found.append(T("IPTC / Photoshop (autor, lugar, textos)", "IPTC / Photoshop (author, place, captions)"))
        elif m == 0xEE and is_adobe(body):
            pass
        elif 0xE0 <= m <= 0xEF:
            found.append(T("otro bloque (APP%d)", "other block (APP%d)") % (m - 0xE0))
        elif m == 0xFE:
            found.append(T("comentario", "comment"))
        elif not 0xC0 <= m <= 0xDF:
            found.append(T("otro bloque (%02X)", "other block (%02X)") % m)
    with open_photo(p) as im:
        names, n = private_in_exif(im)
    if exif_blocks > 1 or (exif_blocks and not n):
        names.append(T("bloque EXIF que no pude leer", "EXIF block that could not be read"))
    return found + names


def private_in_png(p):
    with open(p, "rb") as f:
        data = f.read()
    found, end, exif_block = [], 8, False
    for typ, a, end in png_chunks(data):
        if typ in PNG_KEEP:
            continue
        if typ in (b"tEXt", b"zTXt", b"iTXt"):
            key = data[a + 8:end - 4].split(b"\x00")[0]
            found.append(T(*XMP) if key.startswith(b"XML:com.adobe.xmp") else T("texto «%s»", "text «%s»") % block_name(key))
        elif typ == b"tIME":
            found.append(T("fecha", "date"))
        elif typ == b"eXIf":
            exif_block = True
        else:
            found.append(T("otro bloque (%s)", "other block (%s)") % block_name(typ))
    if data[end:].strip(b"\x00"):
        found.append(T(*EXTRA_END))
    with open_photo(p) as im:
        names, n = private_in_exif(im)
    if exif_block and not n:
        names.append(T("bloque EXIF que no pude leer", "EXIF block that could not be read"))
    return found + names


def private_in_webp(p):
    with open(p, "rb") as f:
        data = f.read()
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise CleanError(T("no es un WEBP válido", "not a valid WEBP"))
    end = 8 + struct.unpack("<I", data[4:8])[0]
    if end > len(data):
        raise CleanError(T("WEBP cortado", "truncated WEBP"))
    found, i, exif_block = [], 12, False
    while i + 8 <= end:
        typ, ln = data[i:i + 4], struct.unpack("<I", data[i + 4:i + 8])[0]
        i += 8 + ln + (ln & 1)
        if i > end + 1:
            raise CleanError(T("WEBP dañado", "damaged WEBP"))
        if typ == b"EXIF":
            exif_block = True
        elif typ == b"XMP ":
            found.append(T(*XMP))
        elif typ not in (b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"):
            found.append(T("otro bloque (%s)", "other block (%s)") % block_name(typ))
    if data[end:].strip(b"\x00"):
        found.append(T(*EXTRA_END))
    with open_photo(p) as im:
        names, n = private_in_exif(im)
    if exif_block and not n:
        names.append(T("bloque EXIF que no pude leer", "EXIF block that could not be read"))
    return found + names


def private_in_tiff(p):
    with open_photo(p) as im:
        if im.format != "TIFF":
            raise CleanError(T("no es un TIFF válido", "not a valid TIFF"))
        found, _ = private_in_exif(im)
        for k in range(1, im.n_frames):
            im.seek(k)
            tags = set(im.tag_v2)
            found += private_in_tags(tags)
            if tags & {0x8769, 0xA005}:
                found.append(T("otros datos EXIF", "other EXIF data"))
    return found


def private_in_heic(p):
    with open_photo(p) as im:
        found = []
        for k in range(getattr(im, "n_frames", 1)):
            im.seek(k)
            names, _ = private_in_exif(im)
            found += names
            if im.info.get("xmp"):
                found.append(T(*XMP))
            if im.info.get("metadata"):
                found.append(T("otros metadatos", "other metadata"))
    return found


def boxes(f, start, end):
    """(type, content start, content end) of every MP4/MOV box between two positions of an open file."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, typ = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - pos
        elif size < 8 and typ == b"\x00\x00\x00\x00":
            return  # QuickTime ends some lists with zeros
        if size < head or pos + size > end:
            raise CleanError(T("video dañado o cortado", "damaged or truncated video"))
        yield typ, pos + head, pos + size
        pos += size


def private_in_boxes(p):
    """MP4/MOV blocks that ffprobe does not list: user data (udta), uuid (XMP and camera makers) and unknown ones."""
    found = []

    def user_data(f, a, b):
        for typ, x, y in boxes(f, a, b):
            if typ == b"meta" and y - x < 200:  # the empty list that ffmpeg may write
                f.seek(x)
                if b"ilst" in f.read(y - x) and not private_items(f, x, y):
                    continue
            found.append(T("datos de la cámara (%s)", "camera data (%s)") % block_name(typ))

    def private_items(f, a, b):
        return any(y > x for typ, x, y in boxes(f, a + 4, b) if typ == b"ilst")

    with open(p, "rb") as f:
        size = os.path.getsize(p)
        for typ, a, b in boxes(f, 0, size):
            if typ == b"moov":
                for t2, a2, b2 in boxes(f, a, b):
                    if t2 == b"udta":
                        user_data(f, a2, b2)
                    elif t2 == b"trak":
                        for t3, a3, b3 in boxes(f, a2, b2):
                            if t3 == b"udta":
                                user_data(f, a3, b3)
                            elif t3 in (b"meta", b"uuid"):
                                found.append(T("datos de la cámara (%s)", "camera data (%s)") % block_name(t3))
                    elif t2 in (b"meta", b"uuid"):
                        found.append(T("datos de la cámara (%s)", "camera data (%s)") % block_name(t2))
            elif typ not in (b"ftyp", b"mdat", b"free", b"skip", b"wide", b"styp", b"sidx", b"moof", b"mfra"):
                found.append(T("datos de la cámara (%s)", "camera data (%s)") % block_name(typ))
    return found


def private_in_video(p):
    d = ffprobe(p)
    found = []

    def look(tags):
        for k, v in (tags or {}).items():
            k = k.lower()
            v = str(v).strip().lower()
            if (k.split("-")[0] in VIDEO_TAGS_OK or (k == "handler_name" and v in VIDEO_HANDLERS_OK)
                    or (k == "encoder" and v == "lavf")):  # "Lavf", without a version: ffmpeg always writes it in MKV
                continue
            found.append(T("metadato «%s»", "metadata «%s»") % block_name(k.encode("latin-1", "replace")))

    look(d.get("format", {}).get("tags"))
    for s in d.get("streams", []):
        look(s.get("tags"))
        if s.get("codec_type") not in ("video", "audio") or s.get("codec_tag_string") in ("gpmd", "tmcd", "djmd", "dbgi"):
            found.append(T("pista de datos (%s: telemetría o GPS)", "data track (%s: telemetry or GPS)")
                         % (s.get("codec_tag_string") or s.get("codec_name")))
        if (s.get("disposition") or {}).get("attached_pic"):
            found.append(T("imagen de portada", "cover image"))
    if d.get("chapters"):
        found.append(T("capítulos", "chapters"))
    if ext(p) in MP4_LIKE:
        found += private_in_boxes(p)
    with open(p, "rb") as f:
        if AVCHD_DATE in f.read(64 << 20):  # AVCHD cameras repeat it several times per second
            found.append(T("fecha dentro de la imagen comprimida (AVCHD); este programa no la quita",
                           "date inside the compressed video (AVCHD); this program does not remove it"))
    return found


COORDS = re.compile(r"\b(lat|lon|latitude|longitude|gps)\w*\b|-?\d{1,3}\.\d{4,}\s*[,; ]\s*-?\d{1,3}\.\d{4,}", re.I)
CAMERA = re.compile(r"\b(iso|shutter|fnum|focal_len|abs_alt|rel_alt)\b", re.I)


def private_in_srt(p):
    """Subtitles are free text: what is recognized is reported, but nothing found does not mean it is clean."""
    with open(p, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
    found = []
    if COORDS.search(text):
        found.append("GPS")
    if DATE_IN_NAME.search(text):
        found.append(T("fecha", "date"))
    if CAMERA.search(text):
        found.append(T("datos de vuelo y de la cámara", "flight and camera data"))
    if not found:
        raise NotChecked(T("es texto libre; no reconocí GPS ni fecha, pero léelo tú", "it is free text; no GPS or date recognized, but read it yourself"))
    return found


READERS = {".jpg": private_in_jpeg, ".jpeg": private_in_jpeg, ".png": private_in_png, ".webp": private_in_webp,
           ".tif": private_in_tiff, ".tiff": private_in_tiff, ".heic": private_in_heic, ".heif": private_in_heic,
           ".srt": private_in_srt}


def private_in(p):
    """Names (never values) of the private data found. Raises CleanError if the file could not be checked."""
    e = ext(p)
    reader = READERS.get(e) or (private_in_video if e in VIDEO else None)
    if reader is None:
        raise NotChecked(T("no sé revisar archivos %s", "this program cannot check %s files") % (e or T("sin extensión", "without extension")))
    try:
        return sorted(set(reader(p)))
    except CleanError:
        raise
    except Exception as err:  # a damaged file can fail anywhere inside Pillow or in the parsers above
        raise CleanError(T("no lo pude leer; puede estar dañado (%s)", "could not be read; it may be damaged (%s)") % type(err).__name__)


def side_files(p):
    """Files next to a video with the same name that carry data of their own (DJI .SRT has GPS)."""
    stem = os.path.splitext(os.path.basename(p))[0].lower()
    folder = os.path.dirname(os.path.abspath(p))
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for n in names:
        s, e = os.path.splitext(n)
        if e.lower() in SIDE and s.lower().lstrip(".").replace(".mp4", "").replace(".mov", "") == stem:
            out.append((n, T(*SIDE[e.lower()])))
    return out


# ----------------------------------------------------------------------------- commands

def collect(paths):
    """(supported files, other files and subfolders found inside the folders, paths that do not exist)."""
    files, others, missing = [], [], []
    for p in paths:
        if os.path.isdir(p):
            for n in sorted(os.listdir(p)):
                q = os.path.join(p, n)
                if os.path.isfile(q) and ext(q) in PHOTO | VIDEO:
                    files.append(q)
                elif n.lower() not in SYSTEM_FILES:
                    others.append(q)
        elif os.path.isfile(p):
            files.append(p)
        else:
            say("  no existe: " + p, "  not found: " + p)
            missing.append(p)
    return files, others, missing


def cmd_check(files, others=(), missing=()):
    """Shows what each file carries. Returns 0 only if every file was checked and none has private data."""
    private, unchecked = 0, len(missing)
    for p in list(files) + list(others):
        name = os.path.basename(os.path.normpath(p))
        try:
            if os.path.isdir(p):
                raise NotChecked(T("es una subcarpeta; revísala aparte", "it is a subfolder; check it separately"))
            found = private_in(p)
        except CleanError as e:
            say("  ? %s: %s: %s" % (name, T("NO REVISADO", "NOT CHECKED"), e))
            unchecked += 1
        else:
            private += bool(found)
            if found:
                say("  ⚠ %s: %s" % (name, ", ".join(found)))
            else:
                say("  ✓ %s: %s" % (name, T("sin datos privados", "no private data")))
        if DATE_IN_NAME.search(name):
            say("      " + T("el nombre del archivo trae la fecha", "the file name contains the date"))
        for n, why in side_files(p) if ext(p) not in SIDE else ():
            say("      " + T("ojo: %s %s; no lo subas", "note: %s %s; do not upload it") % (n, why))
    total = len(files) + len(others) + len(missing)
    if not total:
        say("No hay archivos para revisar.", "No files to check.")
        return 1
    say("Total: %d · con datos privados: %d · no revisados: %d" % (total, private, unchecked),
        "Total: %d · with private data: %d · not checked: %d" % (total, private, unchecked))
    return 1 if private or unchecked else 0


def output_name(src, i, keep, used):
    e = ext(src)
    if e in PHOTO:
        new_ext = e if e in (".jpg", ".jpeg", ".png") else ".jpg"
        base = os.path.splitext(os.path.basename(src))[0] if keep else T("foto", "photo") + "_%02d" % i
    else:
        new_ext = e if e in (".mp4", ".mov", ".mkv") else ".mp4"
        base = os.path.splitext(os.path.basename(src))[0] if keep else "video_%02d" % i
    name, n = base + new_ext, 2
    while name.lower() in used:
        name, n = "%s_%d%s" % (base, n, new_ext), n + 1
    used.add(name.lower())
    return name


def cmd_clean(files, out_dir, keep, others=(), missing=()):
    if not files:
        say("No hay fotos ni videos para limpiar.", "No photos or videos to clean.")
        return 1
    out_dir = os.path.abspath(out_dir or os.path.join(os.path.dirname(os.path.abspath(files[0])),
                                                      T("sin_metadatos", "no_metadata")))
    os.makedirs(out_dir, exist_ok=True)
    used, bad, counts = {n.lower() for n in os.listdir(out_dir)}, len(missing), {"photo": 0, "video": 0}
    for src in files:
        e = ext(src)
        if e not in PHOTO | VIDEO:
            say("  salto (tipo no soportado): " + src, "  skipped (unsupported type): " + src)
            bad += 1
            continue
        if os.path.dirname(os.path.abspath(src)) == out_dir:
            continue
        kind = "photo" if e in PHOTO else "video"
        counts[kind] += 1
        dst = os.path.join(out_dir, output_name(src, counts[kind], keep, used))
        incomplete = False
        try:
            if e in (".jpg", ".jpeg"):
                clean_jpeg(src, dst)
            elif e == ".png":
                clean_png(src, dst)
            elif e in PHOTO:
                clean_reencode(src, dst)
            else:
                incomplete = clean_video(src, dst)
            left = private_in(dst)
            os.utime(dst, (NEUTRAL_TIME, NEUTRAL_TIME))
        except Exception as err:  # one bad file must not stop the batch
            why = err if isinstance(err, CleanError) else T(
                "no la pude limpiar; puede estar dañada (%s)", "could not be cleaned; it may be damaged (%s)") % type(err).__name__
            say("  ✗ %s: %s" % (os.path.basename(src), why))
            try:
                if os.path.exists(dst):
                    os.remove(dst)
            except OSError:
                say("      " + T("borra a mano %s: no quedó limpio", "delete %s by hand: it is not clean") % dst)
            bad += 1
            continue
        bad += bool(left) or incomplete
        msg = T("limpio", "clean") if not left else T("⚠ quedan: ", "⚠ still has: ") + ", ".join(left)
        say("  %s -> %s: %s" % (os.path.basename(src), os.path.basename(dst), msg))
        if incomplete:
            say("      " + T("⚠ el original está cortado o dañado: la copia solo trae lo que se pudo leer; mírala antes de subirla",
                             "⚠ the original is cut or damaged: the copy only has what could be read; watch it before you upload it"))
        if keep and DATE_IN_NAME.search(os.path.basename(dst)):
            say("      " + T("el nombre trae la fecha; quita --keep-names si no quieres que se vea",
                             "the name contains the date; drop --keep-names if you do not want it seen"))
        for n, why in side_files(src):
            say("      " + T("no copié %s: %s", "did not copy %s: it %s") % (n, why))
    skipped = [os.path.basename(q) for q in others if os.path.abspath(q) != out_dir]
    if skipped:
        say(T("No copié (no sé limpiarlos): ", "Not copied (cannot be cleaned): ") + ", ".join(skipped))
    if bad:
        say("Con problemas: %d. Revisa los avisos de arriba." % bad, "With problems: %d. See the messages above." % bad)
    say(T("Listas en: ", "Ready in: ") + out_dir)
    return 1 if bad else 0


def print_licenses():
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.txt"):
        with open(os.path.join(here, name), encoding="utf-8") as f:
            print(f.read())


def main(argv=None):
    global LANG
    argv = list(sys.argv[1:] if argv is None else argv)
    lang = (os.environ.get("LANG") or (locale.getlocale()[0] or "")).lower()
    LANG = "es" if lang.startswith(("es", "spanish")) else "en"
    if "--lang" in argv:
        k = argv.index("--lang")
        if k + 1 < len(argv):
            LANG = "es" if argv[k + 1].lower().startswith("es") else "en"
            del argv[k:k + 2]
    dropped = bool(argv) and argv[0] not in ("check", "clean", "verify", "-h", "--help", "--version", "--licenses")
    if dropped:  # files dragged onto the .exe
        argv = ["clean"] + argv
    ap = argparse.ArgumentParser(
        prog="metadata_cleaner",
        description=T("Quita de fotos y videos el GPS, la fecha, la cámara y otros datos ocultos. No toca los originales.",
                      "Removes GPS, date, camera and other hidden data from photos and videos. Never touches the originals."))
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--licenses", action="store_true",
                    help=T("licencias de lo que trae el .exe", "licenses of the software inside the .exe"))
    if argv[:1] == ["--licenses"]:
        print_licenses()
        return 0
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check", help=T("muestra qué datos ocultos trae cada archivo", "shows the hidden data in each file"))
    c.add_argument("paths", nargs="+")
    k = sp.add_parser("clean", help=T("hace copias limpias", "makes clean copies"))
    k.add_argument("paths", nargs="+")
    k.add_argument("-o", "--out", help=T("carpeta de salida", "output folder"))
    k.add_argument("--keep-names", action="store_true",
                   help=T("conserva los nombres originales (pueden traer la fecha)",
                          "keep the original names (they may contain the date)"))
    v = sp.add_parser("verify", help=T("comprueba que no quede nada privado", "checks that nothing private is left"))
    v.add_argument("paths", nargs="+")
    a = ap.parse_args(argv)
    try:
        files, others, missing = collect(a.paths)
        if a.cmd == "clean":
            code = cmd_clean(files, a.out, a.keep_names, others, missing)
        else:
            code = cmd_check(files, others, missing)
    except CleanError as e:
        print("ERROR: " + str(e), file=sys.stderr)
        code = 2
    if dropped and getattr(sys, "frozen", False):
        input(T("\nPresiona Enter para cerrar...", "\nPress Enter to close..."))
    return code


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
