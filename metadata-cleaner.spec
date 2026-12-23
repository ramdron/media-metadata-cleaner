# Build: python -m PyInstaller --clean metadata-cleaner.spec
# pillow_heif is left out on purpose: it brings x265 (GPLv2) and libheif/libde265 (LGPLv3).
# PIL._avif is left out because the program does not open AVIF: it brings libaom and dav1d.
# If a version changes here, update THIRD_PARTY_NOTICES.txt.
# The network modules are left out too: the program never connects to anything.
a = Analysis(
    ["metadata_cleaner.py"],
    datas=[("LICENSE", "."), ("THIRD_PARTY_NOTICES.txt", ".")],
    excludes=["pillow_heif", "tkinter", "PIL._avif", "PIL._imagingtk", "PIL.ImageTk", "ssl", "_ssl", "_hashlib"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="metadata-cleaner", console=True, upx=False)
