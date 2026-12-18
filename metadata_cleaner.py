#!/usr/bin/env python3
"""RamDron Metadata Cleaner (media-metadata-cleaner).

Removes the hidden data that photos and videos carry before you post them: GPS position, date and time,
camera make, model and serial number, editing software, author, comments and telemetry tracks.

  metadata_cleaner.py check  FILES_OR_FOLDERS...        what each file carries (names only, never the values)
  metadata_cleaner.py clean  FILES_OR_FOLDERS... [-o DIR] [--keep-names]
  metadata_cleaner.py verify FILES_OR_FOLDERS...        exit code 1 if anything private is left

Dragging files onto the .exe runs `clean`. The originals are never modified.

- JPEG: the metadata blocks are removed and the image data is copied byte for byte (no quality loss).
- PNG: text, date and EXIF chunks are removed; the image data is copied as is.
- HEIC, WEBP and TIFF: saved as a new JPEG at quality 95 (these formats carry metadata in many places).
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

__version__ = "0.1.0"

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
                0xA430: ("dueño de la cámara", "camera owner")}
VIDEO_TAG_HINTS = ("creation", "date", "time", "location", "gps", "xyz", "make", "model", "serial", "author", "artist",
                   "copyright", "comment", "description", "title", "encoder", "software", "android", "apple", "dji")
DATE_IN_NAME = re.compile(r"(19|20)\d{2}[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])")


class CleanError(Exception):
    pass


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
    return json.loads(r.stdout or "{}")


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
    """Yield (marker, start, end) for every header segment up to and including the first SOS,
    then ('scan', start, end_of_image)."""
    if data[:2] != b"\xff\xd8":
        raise CleanError(T("no es un JPEG válido", "not a valid JPEG"))
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            raise CleanError(T("JPEG dañado", "damaged JPEG"))
        while data[i] == 0xFF:  # fill bytes
            i += 1
        m = data[i]
        i += 1
        if m in (0x01,) or 0xD0 <= m <= 0xD7:
            continue
        if m == 0xD9:
            return
        ln = struct.unpack(">H", data[i:i + 2])[0]
        yield m, i - 2, i + ln
        i += ln
        if m == 0xDA:  # start of scan: the image data follows until EOI
            end = image_end(data, i)
            yield "scan", i, end
            return


def image_end(data, i):
    """Position right after the EOI that closes the main image. Inside compressed data every 0xFF is followed by
    0x00 or a restart marker, so the first FF D9 is the real end. Anything after it (DJI/Samsung preview images,
    MPF data, appended files) is dropped: those extra images carry their own metadata."""
    j = data.find(b"\xff\xd9", i)
    if j < 0:
        raise CleanError(T("JPEG cortado (sin final)", "truncated JPEG (no end marker)"))
    return j + 2


def jpeg_orientation(data):
    Image, _ = pil()
    with Image.open(io.BytesIO(data)) as im:
        return im.getexif().get(0x0112, 1)


def clean_jpeg(src, dst):
    with open(src, "rb") as f:
        data = f.read()
    orient = jpeg_orientation(data)
    out = bytearray(b"\xff\xd8")
    wrote_app0 = False
    for m, a, b in jpeg_segments(data):
        if m == "scan":
            out += data[a:b]
            break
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
    while i + 8 <= len(data):
        ln = struct.unpack(">I", data[i:i + 4])[0]
        typ = data[i + 4:i + 8]
        yield typ, i, i + 12 + ln
        i += 12 + ln
        if typ == b"IEND":
            return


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

def clean_reencode(src, dst):
    Image, ImageOps = pil()
    try:
        im = Image.open(src)
    except Exception:
        raise CleanError(T("no pude abrir la foto (para HEIC: pip install pillow-heif)",
                           "could not open the photo (for HEIC: pip install pillow-heif)"))
    with im:
        im = ImageOps.exif_transpose(im)
        icc = im.info.get("icc_profile")
        im = im.convert("RGB")
        im.info = {}
        im.save(dst, "JPEG", quality=95, subsampling=0, optimize=True, icc_profile=icc)


# ----------------------------------------------------------------------------- video

def clean_video(src, dst):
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
    if r.returncode != 0:
        raise CleanError("ffmpeg: " + r.stderr.decode("utf-8", "replace").strip()[:400])


# ----------------------------------------------------------------------------- checking

def private_in_photo(p):
    """Names (never values) of private data found in a photo."""
    Image, _ = pil()
    found = []
    with Image.open(p) as im:
        ex = im.getexif()
        tags = dict(ex)
        for sub in (0x8769, 0xA005):
            try:
                tags.update(ex.get_ifd(sub))
            except Exception:
                pass
        for tag, names in EXIF_PRIVATE.items():
            if tag in tags and (tag != 0x8825 or ex.get_ifd(0x8825)):
                found.append(T(*names))
        info = im.info
        if info.get("xmp") or any(str(k).lower().startswith(("xml:com.adobe.xmp", "xmp")) for k in info):
            found.append(T("XMP (puede traer fecha y ubicación)", "XMP (may carry date and location)"))
        if "comment" in info:
            found.append(T("comentario", "comment"))
        for k in info:  # PNG text chunks and similar
            if isinstance(k, str) and k.lower() not in ("comment", "xmp") and any(
                    h in k.lower() for h in ("date", "time", "author", "software", "creat", "description",
                                             "title", "copyright", "gps", "location")):
                found.append(T("texto «%s»" % k, "text «%s»" % k))
    if ext(p) in (".jpg", ".jpeg"):
        with open(p, "rb") as f:
            data = f.read()
        try:
            for m, a, b in jpeg_segments(data):
                if m == "scan":
                    if data[b:].strip(b"\x00"):
                        found.append(T("imagen o datos extra al final", "extra image or data at the end"))
                    break
                if m == 0xE2 and data[a + 4:a + 8] == b"MPF\x00":
                    found.append(T("vista previa extra (MPF)", "extra preview image (MPF)"))
        except CleanError:
            pass
    return sorted(set(found))


def private_in_video(p):
    d = ffprobe(p)
    found = []
    tags = {k.lower(): v for k, v in (d.get("format", {}).get("tags") or {}).items()}
    for k in tags:
        if k in ("major_brand", "minor_version", "compatible_brands"):
            continue
        if any(h in k for h in VIDEO_TAG_HINTS):
            found.append(T("metadato «%s»" % k, "metadata «%s»" % k))
    for s in d.get("streams", []):
        st = {k.lower() for k in (s.get("tags") or {})}
        if any(h in k for k in st for h in ("creation", "date", "location", "gps")):
            found.append(T("fecha o lugar en una pista", "date or place in a stream"))
        if s.get("codec_type") in ("data", "subtitle") or s.get("codec_tag_string") in ("gpmd", "tmcd", "djmd", "dbgi"):
            found.append(T("pista de datos (%s: telemetría o GPS)", "data track (%s: telemetry or GPS)")
                         % (s.get("codec_tag_string") or s.get("codec_name")))
        if (s.get("disposition") or {}).get("attached_pic"):
            found.append(T("imagen de portada", "cover image"))
    if d.get("chapters"):
        found.append(T("capítulos", "chapters"))
    return sorted(set(found))


def private_in(p):
    e = ext(p)
    if e in PHOTO:
        return private_in_photo(p)
    if e in VIDEO:
        return private_in_video(p)
    return []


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
    files = []
    for p in paths:
        if os.path.isdir(p):
            for n in sorted(os.listdir(p)):
                q = os.path.join(p, n)
                if os.path.isfile(q) and ext(q) in PHOTO | VIDEO:
                    files.append(q)
        elif os.path.isfile(p):
            files.append(p)
        else:
            say("  no existe: " + p, "  not found: " + p)
    return files


def cmd_check(files):
    bad = 0
    for p in files:
        try:
            found = private_in(p)
        except CleanError as e:
            say("  ? %s: %s" % (os.path.basename(p), e))
            bad += 1
            continue
        bad += bool(found)
        name = os.path.basename(p)
        if found:
            say("  ⚠ %s: %s" % (name, ", ".join(found)))
        else:
            say("  ✓ %s: %s" % (name, T("sin datos privados", "no private data")))
        if DATE_IN_NAME.search(name):
            say("      " + T("el nombre del archivo trae la fecha", "the file name contains the date"))
        for n, why in side_files(p):
            say("      " + T("ojo: %s %s; no lo subas", "note: %s %s; do not upload it") % (n, why))
    return bad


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


def cmd_clean(files, out_dir, keep):
    if not files:
        say("No hay fotos ni videos para limpiar.", "No photos or videos to clean.")
        return 1
    out_dir = os.path.abspath(out_dir or os.path.join(os.path.dirname(os.path.abspath(files[0])),
                                                      T("sin_metadatos", "no_metadata")))
    os.makedirs(out_dir, exist_ok=True)
    used, bad, counts = {n.lower() for n in os.listdir(out_dir)}, 0, {"photo": 0, "video": 0}
    for src in files:
        e = ext(src)
        if e not in PHOTO | VIDEO:
            say("  salto (tipo no soportado): " + src, "  skipped (unsupported type): " + src)
            continue
        if os.path.dirname(os.path.abspath(src)) == out_dir:
            continue
        kind = "photo" if e in PHOTO else "video"
        counts[kind] += 1
        dst = os.path.join(out_dir, output_name(src, counts[kind], keep, used))
        try:
            if e in (".jpg", ".jpeg"):
                clean_jpeg(src, dst)
            elif e == ".png":
                clean_png(src, dst)
            elif e in PHOTO:
                clean_reencode(src, dst)
            else:
                clean_video(src, dst)
            left = private_in(dst)
        except CleanError as err:
            say("  ✗ %s: %s" % (os.path.basename(src), err))
            if os.path.exists(dst):
                os.remove(dst)
            bad += 1
            continue
        os.utime(dst, (NEUTRAL_TIME, NEUTRAL_TIME))
        bad += bool(left)
        msg = T("limpio", "clean") if not left else T("⚠ quedan: ", "⚠ still has: ") + ", ".join(left)
        say("  %s -> %s: %s" % (os.path.basename(src), os.path.basename(dst), msg))
        if keep and DATE_IN_NAME.search(os.path.basename(dst)):
            say("      " + T("el nombre trae la fecha; quita --keep-names si no quieres que se vea",
                             "the name contains the date; drop --keep-names if you do not want it seen"))
        for n, why in side_files(src):
            say("      " + T("no copié %s: %s", "did not copy %s: it %s") % (n, why))
    say(T("Listas en: ", "Ready in: ") + out_dir)
    return 1 if bad else 0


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
    dropped = bool(argv) and argv[0] not in ("check", "clean", "verify", "-h", "--help", "--version")
    if dropped:  # files dragged onto the .exe
        argv = ["clean"] + argv
    ap = argparse.ArgumentParser(
        prog="metadata_cleaner",
        description=T("Quita de fotos y videos el GPS, la fecha, la cámara y otros datos ocultos. No toca los originales.",
                      "Removes GPS, date, camera and other hidden data from photos and videos. Never touches the originals."))
    ap.add_argument("--version", action="version", version=__version__)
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
        files = collect(a.paths)
        if a.cmd == "clean":
            code = cmd_clean(files, a.out, a.keep_names)
        else:
            code = cmd_check(files)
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
