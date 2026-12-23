"""Tests for metadata_cleaner. Run: python -m unittest discover -s tests

All test files are generated here (no real photos). Video tests run only if ffmpeg is in PATH."""
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import metadata_cleaner as mc  # noqa: E402
from PIL import Image  # noqa: E402

FAKE_GPS = {1: "N", 2: (19.0, 25.0, 57.0), 3: "W", 4: (99.0, 7.0, 59.0)}  # made-up point


def make_exif(orientation=1):
    ex = Image.Exif()
    ex[0x010F] = "CameraMaker"
    ex[0x0110] = "Model X"
    ex[0x0132] = "2026:01:02 03:04:05"
    ex[0x0131] = "Editor 1.0"
    ex[0x013B] = "Someone"
    if orientation != 1:
        ex[0x0112] = orientation
    ex.get_ifd(0x8769).update({0x9003: "2026:01:02 03:04:05", 0xA431: "SN123456"})
    ex.get_ifd(0x8825).update(FAKE_GPS)
    return ex


def gradient(w=64, h=48):
    im = Image.new("RGB", (w, h))
    im.putdata([(x * 4 % 256, y * 5 % 256, (x + y) % 256) for y in range(h) for x in range(w)])
    return im


def add_segment(jpeg, marker, payload):
    """Insert a raw segment right after SOI."""
    seg = bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload
    return jpeg[:2] + seg + jpeg[2:]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        mc.LANG = "en"

    def tearDown(self):
        self.tmp.cleanup()

    def p(self, name):
        return os.path.join(self.d, name)

    def write(self, name, data):
        os.makedirs(os.path.dirname(self.p(name)), exist_ok=True)
        with open(self.p(name), "wb") as f:
            f.write(data)
        return self.p(name)

    def run_cli(self, *args):
        """(exit code, printed text)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mc.main(["--lang", "en"] + list(args))
        return code, out.getvalue()

    def assert_not_checked(self, path):
        code, text = self.run_cli("verify", path)
        self.assertEqual(code, 1, text)
        self.assertIn("NOT CHECKED", text)
        self.assertNotIn("no private data", text)


class TestJpeg(Base):
    def make(self, orientation=1):
        buf = io.BytesIO()
        gradient().save(buf, "JPEG", quality=90, exif=make_exif(orientation).tobytes())
        data = buf.getvalue()
        data = add_segment(data, 0xFE, b"a comment")
        data = add_segment(data, 0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>2026</x:xmpmeta>")
        data = add_segment(data, 0xE2, b"MPF\x00" + b"\x00" * 16)
        trailing = io.BytesIO()
        gradient(16, 12).save(trailing, "JPEG", exif=make_exif().tobytes())
        data += trailing.getvalue()  # preview image appended after the main one, like some cameras do
        src = self.p("IMG_20260102_030405.jpg")
        with open(src, "wb") as f:
            f.write(data)
        return src

    def test_before_has_private_data(self):
        found = mc.private_in(self.make())
        for want in ("GPS", "camera make", "serial number", "original date", "XMP (may carry date and location)",
                     "comment", "extra preview image (MPF)", "extra image or data at the end"):
            self.assertIn(want, found)

    def test_clean_removes_everything_and_keeps_pixels(self):
        src = self.make()
        dst = self.p("out.jpg")
        mc.clean_jpeg(src, dst)
        self.assertEqual(mc.private_in(dst), [])
        with Image.open(src) as a, Image.open(dst) as b:
            self.assertEqual(a.tobytes(), b.tobytes())  # same compressed data -> same pixels

    def test_rotation_is_kept(self):
        src = self.make(orientation=6)
        dst = self.p("rot.jpg")
        mc.clean_jpeg(src, dst)
        self.assertEqual(mc.private_in(dst), [])
        with Image.open(dst) as b:
            self.assertEqual(b.getexif().get(0x0112), 6)
            self.assertEqual(len(b.getexif()), 1)

    def test_original_untouched(self):
        src = self.make()
        with open(src, "rb") as f:
            before = f.read()
        mc.main(["--lang", "en", "clean", src, "-o", self.p("out")])
        with open(src, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(sorted(os.listdir(self.p("out"))), ["photo_01.jpg"])


class TestPng(Base):
    def test_png(self):
        from PIL import PngImagePlugin
        info = PngImagePlugin.PngInfo()
        info.add_text("Creation Time", "2026-01-02")
        info.add_text("Software", "Editor")
        src, dst = self.p("a.png"), self.p("b.png")
        gradient().save(src, pnginfo=info, exif=make_exif().tobytes())
        self.assertTrue(mc.private_in(src))
        mc.clean_png(src, dst)
        self.assertEqual(mc.private_in(dst), [])
        with Image.open(src) as a, Image.open(dst) as b:
            self.assertEqual(a.tobytes(), b.tobytes())


class TestReencode(Base):
    def test_webp(self):
        src, dst = self.p("a.webp"), self.p("a.jpg")
        gradient().save(src, "WEBP", exif=make_exif().tobytes())
        self.assertIn("GPS", mc.private_in(src))
        mc.clean_reencode(src, dst)
        self.assertEqual(mc.private_in(dst), [])


class TestNames(Base):
    def test_neutral_names_and_side_files(self):
        src = self.p("DJI_20260102030405_0001_D.jpg")
        gradient().save(src, "JPEG", exif=make_exif().tobytes())
        with open(self.p("DJI_20260102030405_0001_D.SRT"), "w") as f:
            f.write("GPS(0,0)")
        mc.main(["--lang", "en", "clean", src, "-o", self.p("out")])
        self.assertEqual(os.listdir(self.p("out")), ["photo_01.jpg"])
        self.assertEqual(mc.side_files(src)[0][0], "DJI_20260102030405_0001_D.SRT")
        self.assertTrue(mc.DATE_IN_NAME.search(os.path.basename(src)))


class TestSafety(Base):
    def test_relative_path_entries_are_ignored(self):
        fake = self.p("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        with open(fake, "w") as f:
            f.write("fake")
        old_path, old_cwd = os.environ.get("PATH", ""), os.getcwd()
        try:
            os.chdir(self.d)
            os.environ["PATH"] = os.pathsep.join([".", ""])
            self.assertIsNone(mc.find_exe("ffmpeg"))
        finally:
            os.environ["PATH"] = old_path
            os.chdir(old_cwd)


def jpeg_bytes(**kw):
    buf = io.BytesIO()
    gradient().save(buf, "JPEG", quality=90, **kw)
    return buf.getvalue()


def png_chunk(typ, body):
    return struct.pack(">I", len(body)) + typ + body + struct.pack(">I", zlib.crc32(typ + body))


def png_bytes(*extra):
    buf = io.BytesIO()
    gradient().save(buf, "PNG")
    data = buf.getvalue()
    return data[:33] + b"".join(png_chunk(t, b) for t, b in extra) + data[33:]  # right after IHDR


DJI_SRT = b"""1
00:00:00,000 --> 00:00:00,033
2026-01-02 03:04:05.000
[iso: 100] [shutter: 1/1000.0] [latitude: 19.432608] [longitude: -99.133209] [rel_alt: 1.2 abs_alt: 2240.1]
"""


class TestVerifyIsHonest(Base):
    """verify may only say "no private data" about files it has really read."""

    def test_clean_files_pass(self):
        self.write("in/a.jpg", jpeg_bytes())
        self.write("in/b.png", png_bytes())
        code, text = self.run_cli("verify", self.p("in"))
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("no private data"), 2)

    def test_unsupported_types_are_not_checked(self):
        gradient().save(self.p("t.tif"), exif=make_exif())
        with open(self.p("t.tif"), "rb") as f:
            raw = f.read()
        for name in ("raw/a.dng", "raw/a.cr2", "raw/a.gif", "raw/noext"):
            self.assert_not_checked(self.write(name, raw))

    def test_unsupported_files_inside_a_folder_count(self):
        self.write("in/a.jpg", jpeg_bytes())
        self.write("in/b.dng", b"II*\x00")
        self.write("in/Thumbs.db", b"x")
        code, text = self.run_cli("verify", self.p("in"))
        self.assertEqual(code, 1)
        self.assertIn("b.dng: NOT CHECKED", text)
        self.assertNotIn("Thumbs.db", text)

    def test_subfolders_empty_folders_and_missing_paths(self):
        self.write("in/a.jpg", jpeg_bytes())
        self.write("in/sub/b.jpg", jpeg_bytes(exif=make_exif()))
        self.assertEqual(self.run_cli("verify", self.p("in"))[0], 1)
        os.makedirs(self.p("empty"))
        self.assertEqual(self.run_cli("verify", self.p("empty"))[0], 1)
        self.assertEqual(self.run_cli("verify", self.p("nothing.jpg"))[0], 1)

    def test_srt(self):
        srt = self.write("a.srt", DJI_SRT)
        self.assertEqual(mc.private_in(srt), ["GPS", "date", "flight and camera data"])
        code, text = self.run_cli("verify", srt)
        self.assertEqual(code, 1)
        self.assertNotIn("19.4326", text)
        self.assertIn("GPS", mc.private_in(self.write("utf16.srt", DJI_SRT.decode().encode("utf-16"))))
        self.assert_not_checked(self.write("b.srt", b"1\n00:00:00,000 --> 00:00:01,000\nHello\n"))

    def test_iptc(self):
        iptc = b"\x1c\x02\x50\x00\x07Someone" + b"\x1c\x02\x5a\x00\x04City"
        body = b"Photoshop 3.0\x008BIM\x04\x04\x00\x00" + struct.pack(">I", len(iptc)) + iptc
        src = self.write("iptc.jpg", add_segment(jpeg_bytes(), 0xED, body))
        self.assertEqual(self.run_cli("verify", src)[0], 1)
        self.assertIn("IPTC / Photoshop (author, place, captions)", mc.private_in(src))
        mc.clean_jpeg(src, self.p("out.jpg"))
        self.assertEqual(mc.private_in(self.p("out.jpg")), [])

    def test_unknown_jpeg_blocks(self):
        for marker, body in ((0xE1, b"Something\x00secret"), (0xE5, b"secret"), (0xEE, b"secret"), (0xE0, b"secret")):
            src = self.write("x.jpg", add_segment(jpeg_bytes(), marker, body))
            self.assertTrue(mc.private_in(src), hex(marker))
            mc.clean_jpeg(src, self.p("y.jpg"))
            self.assertEqual(mc.private_in(self.p("y.jpg")), [])

    def test_block_hidden_between_the_scans_of_a_progressive_jpeg(self):
        data = jpeg_bytes(progressive=True)
        second = data.index(b"\xff\xda", data.index(b"\xff\xda") + 2)
        body = b"hidden"
        src = self.write("p.jpg", data[:second] + b"\xff\xfe" + struct.pack(">H", len(body) + 2) + body + data[second:])
        self.assertIn("comment", mc.private_in(src))
        mc.clean_jpeg(src, self.p("q.jpg"))
        with open(self.p("q.jpg"), "rb") as f:
            self.assertEqual(f.read(), self.reference(data))

    def reference(self, data):
        mc.clean_jpeg(self.write("ref.jpg", data), self.p("ref_out.jpg"))
        with open(self.p("ref_out.jpg"), "rb") as f:
            return f.read()

    def test_exif_tags_without_a_name_are_reported(self):
        ex = Image.Exif()
        ex[0x9C9D] = "Someone".encode("utf-16-le")  # author written by Windows
        self.assertEqual(mc.private_in(self.write("w.jpg", jpeg_bytes(exif=ex))), ["artist"])
        ex = Image.Exif()
        ex[0xC4A5] = b"PrintIM"
        self.assertEqual(mc.private_in(self.write("w.jpg", jpeg_bytes(exif=ex))), ["other EXIF data"])

    def test_unreadable_exif_is_reported(self):
        src = self.write("e.jpg", add_segment(jpeg_bytes(), 0xE1, b"Exif\x00\x00" + b"garbage"))
        try:
            self.assertTrue(mc.private_in(src))
        except mc.CleanError:
            pass

    def test_png_blocks(self):
        for typ, body, want in ((b"tEXt", b"My notes\x00home address", "text «My notes»"),
                                (b"zTXt", b"Place\x00\x00" + zlib.compress(b"City"), "text «Place»"),
                                (b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<x/>", "XMP (may carry date and location)"),
                                (b"tIME", struct.pack(">HBBBBB", 2026, 1, 2, 3, 4, 5), "date"),
                                (b"prVt", b"secret", "other block (prVt)")):
            src = self.write("a.png", png_bytes((typ, body)))
            self.assertEqual(mc.private_in(src), [want])
            mc.clean_png(src, self.p("b.png"))
            self.assertEqual(mc.private_in(self.p("b.png")), [])
        self.assertEqual(mc.private_in(self.write("c.png", png_bytes() + b"secret")), ["extra image or data at the end"])

    def test_webp_and_tiff_blocks(self):
        gradient().save(self.p("a.webp"), xmp=b"<x:xmpmeta/>")
        self.assertEqual(mc.private_in(self.p("a.webp")), ["XMP (may carry date and location)"])
        gradient().save(self.p("clean.webp"))
        self.assertEqual(mc.private_in(self.p("clean.webp")), [])
        gradient().save(self.p("clean.tif"))
        self.assertEqual(mc.private_in(self.p("clean.tif")), [])
        gradient().save(self.p("a.tif"), tiffinfo={0x83BB: b"\x1c\x02\x5a\x00\x04City", 0x010E: "home"})
        self.assertEqual(mc.private_in(self.p("a.tif")), ["IPTC (author, place, captions)", "image description"])
        second = gradient()
        second.encoderinfo = {"tiffinfo": {0x013B: "Someone"}}
        gradient().save(self.p("pages.tif"), save_all=True, append_images=[second])
        self.assertIn("artist", mc.private_in(self.p("pages.tif")))

    def test_damaged_files_are_not_checked(self):
        jpg, png = jpeg_bytes(), png_bytes()
        gradient().save(self.p("g.webp"))
        with open(self.p("g.webp"), "rb") as f:
            webp = f.read()
        for name, data in (("cut.jpg", jpg[:len(jpg) // 2]), ("cut2.jpg", jpg[:30]), ("empty.jpg", b""), ("text.jpg", b"hello"),
                           ("cut.png", png[:len(png) // 2]), ("empty.png", b""), ("cut.webp", webp[:60]), ("x.tif", b"II*\x00"),
                           ("x.heic", b"\x00\x00\x00\x18ftypheic")):
            self.assert_not_checked(self.write("bad/" + name, data))

    @unittest.skipUnless(mc.find_exe("ffprobe"), "ffprobe not in PATH")
    def test_damaged_video_is_not_checked(self):
        self.assert_not_checked(self.write("cut.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40))

    def test_licenses(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(mc.main(["--licenses"]), 0)
        for name in ("Pillow", "Python", "PyInstaller", "Expat", "libmpdec", "mimalloc", "HACL", "UNICODE LICENSE", "bzip2", "Mersenne"):
            self.assertIn(name, out.getvalue())

    def test_heic(self):
        try:
            import pillow_heif
        except ImportError:
            self.skipTest("pillow-heif not installed")
        try:
            heif = pillow_heif.from_pillow(gradient(128, 96))
            heif.save(self.p("clean.heic"))
            heif.save(self.p("a.heic"), exif=make_exif().tobytes(), xmp=b"<x:xmpmeta/>")
        except RuntimeError as e:
            self.skipTest("this pillow-heif cannot write HEIC: %s" % e)
        self.assertEqual(mc.private_in(self.p("clean.heic")), [])
        found = mc.private_in(self.p("a.heic"))
        self.assertIn("GPS", found)
        self.assertIn("XMP (may carry date and location)", found)


class TestBatch(Base):
    def test_a_damaged_photo_does_not_stop_the_batch(self):
        good = jpeg_bytes(exif=make_exif())
        self.write("in/a.jpg", good)
        self.write("in/b.jpg", good[:len(good) // 2])
        self.write("in/c.jpg", b"")
        self.write("in/d.jpg", good[:2] + b"\xff\xe1\x00")
        self.write("in/e.png", b"\x89PNG\r\n\x1a\n\x00\x00")
        self.write("in/f.webp", b"RIFF")
        self.write("in/z.jpg", good)
        code, text = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        self.assertEqual(code, 1)
        self.assertEqual(text.count("✗"), 5, text)
        out = sorted(os.listdir(self.p("out")))
        self.assertEqual(len(out), 2, out)
        for n in out:
            self.assertEqual(mc.private_in(os.path.join(self.p("out"), n)), [])

    def test_an_unexpected_error_does_not_stop_the_batch(self):
        self.write("in/a.jpg", jpeg_bytes())
        self.write("in/b.png", png_bytes())
        real = mc.clean_jpeg

        def fail(src, dst):
            self.write("out/" + os.path.basename(dst), b"half written")
            raise MemoryError
        mc.clean_jpeg = fail
        try:
            code, _ = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        finally:
            mc.clean_jpeg = real
        self.assertEqual(code, 1)
        self.assertEqual(os.listdir(self.p("out")), ["photo_02.png"])

    def test_what_was_not_cleaned_is_said(self):
        self.write("in/a.jpg", jpeg_bytes())
        self.write("in/b.dng", b"II*\x00")
        code, text = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        self.assertEqual(code, 0)
        self.assertIn("Not copied (cannot be cleaned): b.dng", text)
        self.assertEqual(self.run_cli("clean", self.p("in/a.jpg"), self.p("in/b.dng"), "-o", self.p("out2"))[0], 1)


@unittest.skipUnless(mc.find_exe("ffmpeg") and mc.find_exe("ffprobe"), "ffmpeg not in PATH")
class TestVideo(Base):
    def test_video(self):
        src, dst = self.p("v.mp4"), self.p("clean.mp4")
        subprocess.run([mc.find_exe("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
                        "-metadata", "creation_time=2026-01-02T03:04:05Z",
                        "-metadata", "location=+19.4325-099.1332/", "-metadata", "make=CameraMaker",
                        "-c:v", "libx264", "-c:a", "aac", "-shortest", src], check=True)
        self.assertTrue(mc.private_in(src))
        mc.clean_video(src, dst)
        self.assertEqual(mc.private_in(dst), [])
        streams = mc.ffprobe(dst)["streams"]
        self.assertEqual(sorted(s["codec_type"] for s in streams), ["audio", "video"])

    def make(self, name, *extra):
        dst = self.p(name)
        subprocess.run([mc.find_exe("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", *extra, dst], check=True)
        return dst

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_an_unreadable_video_gets_a_clear_message(self):
        """ffmpeg's own text has the full path (with the name of the user) and memory addresses."""
        data = self.read(self.make("v.mp4", "-c:v", "libx264", "-c:a", "aac"))
        self.write("in/a cut.mp4", data[:len(data) // 2])
        self.write("in/b empty.mov", b"")
        self.write("in/c text.mp4", b"hello")
        self.write("in/z.mp4", data)
        code, text = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        self.assertEqual(code, 1)
        self.assertEqual(text.count("damaged or unreadable video"), 3, text)
        self.assertIn("z.mp4 -> video_04.mp4: clean", text)
        self.assertEqual(os.listdir(self.p("out")), ["video_04.mp4"])
        self.assertNotIn("moov", text)
        self.assertNotIn(self.p("in"), text)

    def test_other_ffmpeg_errors_do_not_show_the_path(self):
        src = self.p("sound.mp4")
        subprocess.run([mc.find_exe("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "sine", "-t", "1", "-c:a", "aac", src], check=True)
        with self.assertRaises(mc.CleanError) as e:
            mc.clean_video(src, self.p("x.mp4"))
        self.assertIn("ffmpeg: ", str(e.exception))
        self.assertNotIn(os.path.dirname(src), str(e.exception))
        self.assertNotIn(" @ ", str(e.exception))

    def test_an_incomplete_video_is_said(self):
        """The copy is made with what could be read, but never in silence."""
        codec = ("-c:v", "libx264", "-c:a", "aac")
        mp4, mkv = self.read(self.make("v.mp4", *codec, "-movflags", "+faststart")), self.read(self.make("v.mkv", *codec))
        self.write("in/a.mp4", mp4[:len(mp4) * 7 // 10])
        self.write("in/b.mkv", mkv[:len(mkv) * 6 // 10])
        k = mp4.index(b"mdat") + 1000
        self.write("in/c.mp4", mp4[:k] + b"\x55" * 5000 + mp4[k + 5000:])
        self.write("in/z.mp4", mp4)
        code, text = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        self.assertEqual(code, 1)
        self.assertEqual(text.count("cut or damaged"), 3, text)
        self.assertIn("With problems: 3", text)
        self.assertEqual(len(os.listdir(self.p("out"))), 4)

    def test_every_container_comes_out_clean(self):
        for name in ("a.mp4", "a.mov", "a.mkv", "a.avi", "a.mts", "a.m4v", "a.3gp"):
            src = self.make(name, "-metadata", "title=home", "-metadata", "comment=secret", "-c:v", "libx264", "-c:a", "aac")
            os.makedirs(self.p("in"), exist_ok=True)
            os.rename(src, self.p("in/" + name))
        code, text = self.run_cli("clean", self.p("in"), "-o", self.p("out"))
        self.assertEqual(code, 0, text)
        code, text = self.run_cli("verify", self.p("out"))
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("no private data"), 7, text)

    def test_blocks_that_ffprobe_does_not_list(self):
        clean = self.p("clean.mp4")
        mc.clean_video(self.make("v.mp4", "-c:v", "libx264", "-c:a", "aac"), clean)
        with open(clean, "rb") as f:
            data = f.read()
        uuid = struct.pack(">I", 8 + 16 + 6) + b"uuid" + b"\x01" * 16 + b"secret"
        self.assertEqual(mc.private_in(self.write("u.mp4", data + uuid)), ["camera data (uuid)"])
        # a camera block inside moov/udta; the file has moov after mdat here, so no offsets change
        plain = self.p("plain.mp4")
        subprocess.run([mc.find_exe("ffmpeg"), "-v", "error", "-y", "-i", clean, "-map_metadata", "-1", "-c", "copy",
                        "-fflags", "+bitexact", plain], check=True)
        with open(plain, "rb") as f:
            data = f.read()
        k = data.rindex(b"moov") - 4
        size = struct.unpack(">I", data[k:k + 4])[0]
        self.assertEqual(k + size, len(data))
        cam = struct.pack(">I", 14) + b"CAME" + b"SN1234"
        udta = struct.pack(">I", 8 + len(cam)) + b"udta" + cam
        src = self.write("cam.mp4", data[:k] + struct.pack(">I", size + len(udta)) + data[k + 4:] + udta)
        self.assertIn("camera data (CAME)", mc.private_in(src))
        mc.clean_video(src, self.p("cam_clean.mp4"))
        self.assertEqual(mc.private_in(self.p("cam_clean.mp4")), [])

    def test_date_inside_avchd_video(self):
        src = self.make("a.mts", "-c:v", "libx264", "-c:a", "aac",
                        "-bsf:v", "h264_metadata=sei_user_data=17ee8c60-f84d-11d9-8cd6-0800200c9a66+MDPM2026")
        self.assertTrue(any("AVCHD" in x for x in mc.private_in(src)))
        code, text = self.run_cli("clean", src, "-o", self.p("out"))
        self.assertEqual(code, 1)  # it is copied as is, so the program has to say that it is still there
        self.assertIn("still has", text)


if __name__ == "__main__":
    unittest.main()
