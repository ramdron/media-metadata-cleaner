"""Tests for metadata_cleaner. Run: python -m unittest discover -s tests

All test files are generated here (no real photos). Video tests run only if ffmpeg is in PATH."""
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
