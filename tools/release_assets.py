"""Generate the native Qt application icon and gather local license notices."""
from __future__ import annotations

from importlib import metadata
from pathlib import Path
import os
import shutil
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QByteArray, QBuffer, QIODevice

from app.ui.brand import mark


def icon(path):
    app = QApplication.instance() or QApplication([])
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    directory = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    pngs = bytearray()
    for n in sizes:
        image = mark(n).toImage()
        data = QByteArray()
        output = QBuffer(data)
        output.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(output, "PNG"):
            raise RuntimeError("Qt could not encode the application icon")
        output.close()
        offset = 6 + len(sizes) * 16 + len(pngs)
        directory.extend(struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0,
                                     1, 32, data.size(), offset))
        pngs.extend(data.data())
    path.write_bytes(directory + pngs)


def licenses(root):
    entries = []
    for name in ("PySide6_Essentials", "shiboken6", "tzdata", "psutil", "pywin32",
                 "pillow", "charset-normalizer", "reportlab", "pyinstaller"):
        dist = metadata.distribution(name)
        entries.append(f"{dist.name} {dist.version}")
        for f in dist.files or []:
            if not ("licenses" in f.parts or f.name.lower().startswith(("license", "copying"))
                    or f.name == "bitstream-vera-license.txt"):
                continue
            if f.suffix.lower() not in ("", ".txt", ".md", ".rst"):
                continue
            source = Path(dist.locate_file(f))
            if not source.is_file():
                continue
            target = root/name/("_".join(f.parts[-2:]))
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, target)
    native = Path(sys.base_prefix)/"LICENSE.txt"
    if native.exists():
        shutil.copyfile(native, root/"Python-LICENSE.txt")
    (root/"components.txt").write_text(
        "VERA NOC 1.0 for Windows\n" + sys.version + "\n" + "\n".join(entries)
        + "\nUses the unmodified PySide6 Qt shared libraries. Keep the _internal "
          "directory and these notices with the executable.\n", encoding="utf-8")


if __name__ == "__main__":
    build = Path("build") / "assets"
    build.mkdir(exist_ok=True, parents=True)
    icon(build / "VeraNOC.ico")
    licenses(build / "notices")
