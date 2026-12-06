from pathlib import Path
from PyInstaller.utils.hooks import collect_delvewheel_libs_directory, get_package_paths

spec_dir = Path(SPECPATH)
dnd = Path(get_package_paths("tkinterdnd2")[1]) / "tkdnd" / "win-x64"
datas, binaries = collect_delvewheel_libs_directory("tesserocr")
datas += [(str(file), "tkinterdnd2/tkdnd/win-x64") for file in dnd.iterdir() if file.suffix != ".lib"]
datas += [(str(spec_dir / "assets" / "tessdata" / model), "tessdata") for model in ("rus.traineddata", "eng.traineddata")]

a = Analysis(
    [str(spec_dir / "main.py")],
    pathex=[str(spec_dir)],
    binaries=binaries,
    datas=datas,
    excludes=["pypdf", "reportlab"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="DocRedactor",
    console=False,
    disable_windowed_traceback=True,
    upx=False,
    manifest=str(spec_dir / "tools" / "DocRedactor.manifest"),
    icon=str(spec_dir / "assets" / "app.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="DocRedactor", upx=False)
