"""Package the Android/Termux client with the same Python QUIC protocol as Windows."""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("__init__", "codes", "protocol", "net", "iroh_adapter", "connection",
           "viewer/__init__", "viewer/session", "viewer/input", "viewer/video")


def build():
    version = (ROOT / "VERSION").read_text().strip()
    out = ROOT / "dist" / f"MarinRemote-Android-{version}.pyz"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in MODULES:
            path = "marinremote/" + name + ".py"
            archive.write(ROOT / path, path)
        archive.writestr("marinremote/config.py",
                         f"VERSION = {version!r}\nDISCOVERY_PORT = 8894\nPEER_PORT = 0\n")
        archive.write(ROOT / "mobile/client.py", "client.py")
        archive.write(ROOT / "mobile/index.html", "index.html")
        archive.writestr("__main__.py", 'import sys, zipfile\nfrom client import serve\n'
                         'with zipfile.ZipFile(sys.argv[0]) as z: page=z.read("index.html")\nserve(page)\n')
    return out


if __name__ == "__main__":
    print(build())
