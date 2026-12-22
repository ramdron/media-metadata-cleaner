# Build: python -m PyInstaller --clean metadata-cleaner.spec
# pillow_heif is left out on purpose: it brings x265 (GPLv2) and libheif/libde265 (LGPLv3).
# The network modules are left out too: the program never connects to anything.
a = Analysis(
    ["metadata_cleaner.py"],
    datas=[("LICENSE", "."), ("THIRD_PARTY_NOTICES.txt", ".")],
    excludes=["pillow_heif", "tkinter", "PIL._imagingtk", "PIL.ImageTk", "ssl", "_ssl", "_hashlib"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="metadata-cleaner", console=True, upx=False)
