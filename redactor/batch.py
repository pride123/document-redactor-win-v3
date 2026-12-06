"""Export confirmed documents with stable names and per-document results."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from re import sub
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from .output import publish


@dataclass(frozen=True)
class ExportJob:
    name: str
    document: object
    boxes: list
    format: str
    reason: str = ""


@dataclass(frozen=True)
class ExportResult:
    name: str
    saved: bool
    detail: str


def filename(stem, format, occupied):
    stem = sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")[:130].rstrip(" .") or "Документ"
    if stem.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} or (
        len(stem.split(".", 1)[0]) == 4 and stem[:3].upper() in {"COM", "LPT"}
        and stem[3] in "123456789¹²³"
    ):
        stem = "_" + stem
    candidate = f"{stem} — очищено.{format}"
    index = 2
    while candidate.casefold() in occupied:
        candidate = f"{stem} — очищено ({index}).{format}"
        index += 1
    occupied.add(candidate.casefold())
    return candidate


def export_document(document, path, boxes, format, progress=lambda *_: None):
    if format == "pdf":
        document.export(path, boxes, progress)
    elif format == "docx":
        document.export_word(path, boxes, progress)
    else:
        raise ValueError("Unknown output format")


def export_folder(folder, jobs, progress):
    occupied = {path.name.casefold() for path in folder.iterdir()}
    results = []
    for index, job in enumerate(jobs, 1):
        progress(index, len(jobs))
        if job.reason:
            results.append(ExportResult(job.name, False, job.reason))
            continue
        stem = PurePosixPath(job.name.replace("\\", "/").split(" › ")[-1]).stem
        output = filename(stem, job.format, occupied)
        try:
            export_document(job.document, folder / output, job.boxes, job.format)
        except FileExistsError:
            results.append(ExportResult(job.name, False, "Имя занято. Повторите экспорт."))
        except Exception:
            results.append(ExportResult(job.name, False, "Не удалось сохранить очищенную копию."))
        else:
            results.append(ExportResult(job.name, True, output))
    return results


def export_batch(target, jobs, zip_output, progress=lambda *_: None):
    target = Path(target).resolve()
    if not zip_output:
        return export_folder(target, jobs, progress)
    if target.exists():
        raise FileExistsError(target)
    # Stage only cleaned output, then publish one new archive atomically.
    with TemporaryDirectory(dir=target.parent, prefix=".cleaned-") as stage:
        stage = Path(stage)
        results = export_folder(stage, jobs, progress)
        if any(row.saved for row in results):
            with publish(target) as stream, ZipFile(stream, "w", ZIP_STORED) as archive:
                for row in results:
                    if row.saved:
                        archive.write(stage / row.detail, row.detail)
        return results
