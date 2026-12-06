"""Export confirmed documents with stable names and per-document results."""
from contextlib import contextmanager
from hashlib import sha256
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from re import sub
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from .document import OpenError
from .jobs import Stopped
from .output import publish
from .sources import MIN_FREE, check_space
from .verify import VerificationError, verify_output


@dataclass(frozen=True)
class ExportJob:
    name: str
    document: object
    boxes: list
    format: str
    reason: str = ""
    marks: list | None = None
    signature: bytes | None = None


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


@contextmanager
def open_job(job):
    if hasattr(job.document, "pages"):
        yield job.document
        return
    document = job.document.open()
    try:
        if job.signature is not None and job.signature != document.signature:
            raise OpenError("Исходник изменился. Импортируйте его заново.")
        yield document
    finally:
        document.close()


def export_job(job, target, progress=lambda *_: None):
    check_space(Path(target).resolve().parent)
    with open_job(job) as document:
        if (job.format == "xlsx" or job.format == "docx" and document.is_word) and job.marks is not None:
            document.export_editable(target, job.marks, progress)
        else:
            export_document(document, target, job.boxes, job.format, progress)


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
            export_job(job, folder / output)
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


class PreparedBatch:
    def __init__(self, target, stage, results, zip_output, hashes):
        self.target = target
        self.stage = stage
        self.results = results
        self.zip_output = zip_output
        self.hashes = hashes

    def close(self):
        self.stage.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def pack(self, checkpoint=lambda: None):
        folder = Path(self.stage.name)
        rows = [row for row in self.results if row.saved]
        if not rows:
            return self.results
        checkpoint()
        if self.zip_output:
            check_space(self.target.parent, MIN_FREE + sum((folder / row.detail).stat().st_size for row in rows))
            with publish(self.target) as stream, ZipFile(stream, "w", ZIP_STORED) as archive:
                for row in rows:
                    checkpoint()
                    digest = sha256()
                    with (folder / row.detail).open("rb") as source, archive.open(row.detail, "w") as output:
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            checkpoint()
                            digest.update(chunk)
                            output.write(chunk)
                    if digest.digest() != self.hashes[row.detail]:
                        raise VerificationError("Проверенная копия изменилась до упаковки.")
                checkpoint()
            return self.results
        published = []
        occupied = {path.name.casefold() for path in self.target.iterdir()}
        for number, row in enumerate(self.results, 1):
            checkpoint()
            if not row.saved:
                published.append(row)
                continue
            path = folder / row.detail
            result = row.detail if row.detail.casefold() not in occupied else filename(
                f"Документ {number:03d}", path.suffix[1:], occupied)
            try:
                if file_digest(path, checkpoint) != self.hashes[row.detail]:
                    raise OSError("Prepared copy changed")
                path.rename(self.target / result)
                occupied.add(result.casefold())
                published.append(ExportResult(row.name, True, result))
            except OSError:
                published.append(ExportResult(row.name, False, "Не удалось опубликовать копию."))
        return published


def file_digest(path, checkpoint):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checkpoint()
            digest.update(chunk)
    return digest.digest()


def prepare_batch(target, jobs, zip_output=True, checkpoint=lambda: None, event=lambda *_: None):
    target = Path(target).resolve()
    directory = target.parent if zip_output else target
    if zip_output and target.exists():
        raise FileExistsError(target)
    check_space(directory)
    stage = TemporaryDirectory(dir=directory, prefix=".cleaned-")
    results = []
    hashes = {}
    try:
        for index, job in enumerate(jobs, 1):
            checkpoint()
            label = f"Файл №{index}"
            if job.reason:
                results.append(ExportResult(label, False, job.reason))
                continue
            name = f"Документ {index:03d} — очищено.{job.format}"
            path = Path(stage.name) / name

            def page_progress(page, total):
                checkpoint()
                event(index, "Обработка", page, total, "")

            verifying = False
            try:
                check_space(directory)
                event(index, "Обработка", 0, 0, "")
                export_job(job, path, page_progress)
                checkpoint()
                verifying = True
                event(index, "Перепроверка", 0, 0, "")
                before = file_digest(path, checkpoint)
                verify_output(path, job.marks or [], checkpoint)
                if file_digest(path, checkpoint) != before:
                    raise VerificationError("Выходной файл изменился во время проверки.")
                hashes[name] = before
            except Stopped:
                raise
            except VerificationError as exc:
                description = str(exc)
                event(index, "Требует внимания", 0, 0, description)
                results.append(ExportResult(label, False, description))
                path.unlink(missing_ok=True)
            except Exception:
                description = "Не удалось создать или полностью перепроверить копию."
                event(index, "Требует внимания" if verifying else "Ошибка", 0, 0, description)
                results.append(ExportResult(label, False, description))
                path.unlink(missing_ok=True)
            else:
                event(index, "Готово", 0, 0, "")
                results.append(ExportResult(label, True, name))
        return PreparedBatch(target, stage, results, zip_output, hashes)
    except BaseException:
        stage.cleanup()
        raise
