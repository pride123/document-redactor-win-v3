import hashlib
import shutil
import sys
import tkinter
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from redactor import __version__


def package(root):
    app = root / "dist" / "DocRedactor"
    if not (app / "DocRedactor.exe").is_file():
        raise FileNotFoundError("Run PyInstaller before packaging")
    licenses = app / "Licenses"
    licenses.mkdir(exist_ok=True)
    for project in ("pypdfium2", "pillow", "tesserocr", "tkinterdnd2", "pyinstaller", "openpyxl", "et-xmlfile", "defusedxml"):
        dist = distribution(project)
        for entry in dist.files:
            parts = entry.parts
            if len(parts) >= 3 and parts[0].endswith(".dist-info") and parts[1] == "licenses":
                target = licenses.joinpath(project, *parts[2:])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(entry), target)
            elif len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1].upper().startswith(("LICENSE", "LICENCE")):
                target = licenses.joinpath(project, parts[1])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(entry), target)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "CPython.txt")
    tk = tkinter.Tk(useTk=False)
    tk_library = Path(tk.eval("info library")).parent / f"tk{tkinter.TkVersion}"
    shutil.copyfile(tk_library / "license.terms", licenses / "Tk-license.terms")
    for filename in ("Tcl-license.terms", "TkDND-license.terms", "libiconv-1.18.tar.gz"):
        shutil.copyfile(root / "assets" / "notices" / filename, licenses / filename)
    shutil.copyfile(root / "assets" / "tessdata" / "LICENSE", licenses / "tessdata-fast.txt")
    shutil.copytree(root / ".wheelhouse" / "libiconv" / "info" / "recipe",
                    licenses / "libiconv-build-recipe", dirs_exist_ok=True)
    for filename in ("ИНСТРУКЦИЯ.txt", "ЛИЦЕНЗИИ.md"):
        shutil.copyfile(root / filename, app / filename)

    output = root / "release" / f"DocRedactor-{__version__}-windows-x64.zip"
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(app.parent).as_posix())
    with ZipFile(output) as archive:
        assert archive.testzip() is None
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".zip.sha256").write_text(f"{digest}  {output.name}\n", encoding="ascii")
    print(f"{output.name} | {output.stat().st_size:,} bytes | SHA-256 {digest}")


if __name__ == "__main__":
    package(Path(__file__).resolve().parents[1])
