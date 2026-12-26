"""Build the WASAPI process loopback helper with the Windows .NET Framework compiler."""
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def build():
    out = ROOT / "build" / "audio"
    out.mkdir(parents=True, exist_ok=True)
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:exe", "/platform:x64", "/optimize+",
                    "/out:MarinAudio.exe", "/reference:System.Web.Extensions.dll", "/codepage:65001",
                    str(ROOT / "player" / "Applications.cs"), str(ROOT / "player" / "MarinAudio.cs")],
                   cwd=out, check=True)
    return out


if __name__ == "__main__":
    print(build())
