"""Build the small WebView2 host using Windows' .NET Framework compiler."""
import hashlib
import os
from pathlib import Path
import subprocess
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SDK = "1.0.3537.50"
SHA256 = "5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa"
URL = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{SDK}/microsoft.web.webview2.{SDK}.nupkg"


def build():
    out = ROOT / "build" / "watch"
    out.mkdir(parents=True, exist_ok=True)
    pkg = out.parent / f"webview2-{SDK}.nupkg"
    if not pkg.exists():
        with urllib.request.urlopen(URL, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise RuntimeError("Unexpected WebView2 SDK digest")
        pkg.write_bytes(data)
    if hashlib.sha256(pkg.read_bytes()).hexdigest() != SHA256:
        raise RuntimeError(f"WebView2 SDK checksum failed: {pkg}")
    with zipfile.ZipFile(pkg) as archive:
        for name in ("lib/net462/Microsoft.Web.WebView2.Core.dll",
                     "runtimes/win-x64/native/WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"):
            (out / Path(name).name).write_bytes(archive.read(name))
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/out:MarinPlayer.exe", "/reference:Microsoft.Web.WebView2.Core.dll",
                    "/reference:System.Web.Extensions.dll", "/codepage:65001",
                    f"/resource:{ROOT / 'player' / 'media.js'},media.js",
                    str(ROOT / "player" / "MarinPlayer.cs")], cwd=out, check=True)
    return out


if __name__ == "__main__":
    print(build())
