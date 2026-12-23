"""Makes the download Timestream installs with one click: the collector with its own small Python, nothing to set up.

    .venv\\Scripts\\python tools\\package.py          -> dist\\Timestream-Collector-win64.zip

Run it with the .venv that has requirements-cv.txt installed: its packages and the Python it was made from go in. Only
files git knows (or would add) are packed, so nothing from collector.json, state or calibration can get in."""
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timestream_collector import __version__  # noqa: E402

PY = Path(sys.base_prefix)
NAME = "Timestream-Collector-win64.zip"
NO_LIB = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages", "__pycache__", "venv", "pydoc_data",
          "lib2to3", "turtle.py", "msilib"}
NO_DLL = ("_test", "_ctypes_test", "tcl", "tk", "_tkinter", "sqlite3", "_sqlite3", "libcrypto", "libssl", "_ssl")
PACKAGES = ("numpy", "numpy.libs", "mss", "winrt", "typing_extensions.py")
KEEP = ("collector.py", "README.md", "timestream_collector/", "imports/example.json.txt", "calibration/README.md")


def junk(p: str) -> bool:
    parts = p.replace("\\", "/").split("/")
    return "__pycache__" in parts or "tests" in parts or p.endswith((".pyi", ".pyc", ".pdb", ".lib", ".a", ".h", ".c", ".pxd"))


def settings() -> dict:
    c = json.loads((ROOT / "collector.example.json").read_text(encoding="utf-8"))
    c["local_cv"]["live"]["enabled"] = True
    c["local_cv"]["interval_sec"] = 2
    return c


def main() -> None:
    out = ROOT / "dist"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    known = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True,
                           text=True, check=True).stdout.split("\n")
    site = Path(sys.prefix) / "Lib" / "site-packages"
    n = 0
    with zipfile.ZipFile(out / NAME, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        def put(src: Path, to: str) -> None:
            nonlocal n
            z.write(src, to)
            n += 1

        for f in known:
            if f and f.startswith(KEEP) and not junk(f) and (ROOT / f).is_file():
                put(ROOT / f, f)
        z.writestr("version.txt", __version__)
        z.writestr("collector.json", json.dumps(settings(), indent=2))
        for f in ("python.exe", "pythonw.exe", "python3.dll", "python313.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
            put(PY / f, "python/" + f)
        # its own places only: never another Python's settings or packages on that PC
        z.writestr("python/python313._pth", "Lib\nDLLs\nLib/site-packages\n..\n")
        for f in sorted((PY / "DLLs").iterdir()):
            if f.suffix in (".pyd", ".dll") and not f.name.lower().startswith(NO_DLL):
                put(f, "python/DLLs/" + f.name)
        for base, dest, skip in ((PY / "Lib", "python/Lib", NO_LIB), (site, "python/Lib/site-packages", set())):
            for top in sorted(base.iterdir()):
                if top.name in skip or skip == set() and not (top.name in PACKAGES or top.name.endswith(".dist-info") and not top.name.startswith("pip-")):
                    continue
                for f in [top] if top.is_file() else sorted(Path(d) / x for d, _s, fs in os.walk(top) for x in fs):
                    rel = f.relative_to(base).as_posix()
                    if not junk(rel):
                        put(f, f"{dest}/{rel}")
    print(f"{NAME} {__version__}: {n} files, {(out / NAME).stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
