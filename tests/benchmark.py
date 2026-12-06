"""Measured offline queue run on deterministic fictional files."""
import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

from redactor.batch import ExportJob, prepare_batch
from redactor.replacements import PROFILES, effective
from redactor.sources import discover
from dataclasses import replace
from tests.fixtures import generate
from tests.version3 import spreadsheet
from tests.workflow import fake_word
import tests.workflow as workflow


class Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (field, ctypes.c_size_t) for field in ("PeakWorkingSetSize", "WorkingSetSize",
                                              "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                                              "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                                              "PagefileUsage", "PeakPagefileUsage")
    ]


def peak_mib():
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    read = ctypes.windll.psapi.GetProcessMemoryInfo
    read.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
    if not read(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.PeakWorkingSetSize / (1024 * 1024)


def run(folder, count):
    if not 10 <= count <= 200:
        raise ValueError("use 10–200 entries")
    generate(folder)
    workflow.ROOT = folder
    fake_word(folder / "demo.docx")
    spreadsheet(folder / "demo.xlsx")
    inputs = [folder / "demo.xlsx"] * 8 + [folder / "text.pdf", folder / "demo.docx"]
    archive = folder / "input.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        for i in range(count):
            source = inputs[i % len(inputs)]
            zip_file.write(source, f"{i:04d}/{source.name}")
    with ZipFile(archive) as zip_file:
        input_bytes = sum(entry.file_size for entry in zip_file.infolist())
    destination = folder / "result.zip"
    destination.unlink(missing_ok=True)
    jobs = []
    start = perf_counter()
    for source in discover([archive]):
        document = source.open()
        try:
            marks = [
                [replace(mark, replacement=effective(mark, PROFILES[1], "[{тип}]"))
                 for mark in document.scan(page)[0]]
                for page in range(document.pages)
            ]
            boxes = [[mark.box for mark in row] for row in marks]
            jobs.append(ExportJob(source.name, source, boxes, source.suffix[1:],
                                  marks=marks, signature=document.signature))
        finally:
            document.close()
    scanned = perf_counter() - start
    last = -1

    def progress(index, state, page, total, reason):
        nonlocal last
        if index != last and (index == 1 or index % 20 == 0):
            print(f"{index}/{count} {state}", flush=True)
        last = index

    with prepare_batch(destination, jobs, event=progress) as checked:
        results = checked.pack()
    passed = sum(result.saved for result in results)
    print(f"files={count} input_bytes={input_bytes} archive_bytes={archive.stat().st_size} "
          f"scan_seconds={scanned:.2f} total_seconds={perf_counter()-start:.2f} "
          f"peak_mib={peak_mib():.1f} passed={passed} excluded={count-passed}", flush=True)
    if passed != count:
        print([result.detail for result in results if not result.saved], flush=True)
        raise RuntimeError("The benchmark fixture yielded exclusions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=120)
    parser.add_argument("--directory", type=Path, default=Path("build/benchmark-v3"))
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    run(args.directory, args.files)
