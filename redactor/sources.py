"""Index archives and open entries in memory, without extracting any path."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from stat import S_ISLNK
from zipfile import BadZipFile, ZipFile

from .document import Document, OpenError, SUPPORTED

FORMATS = (*SUPPORTED, ".docx")
MAX_ZIP_ENTRIES = 200
MAX_ZIP_BYTES = 192 * 1024 * 1024
MAX_ENTRY_BYTES = 48 * 1024 * 1024


@dataclass(frozen=True)
class Source:
    path: Path
    name: str
    member: object = None
    stamp: tuple | None = None
    reason: str = ""

    def open(self):
        if self.reason:
            raise OpenError(self.reason)
        payload = None
        if self.member is not None:
            if fingerprint(self.path) != self.stamp:
                raise OpenError("ZIP изменился. Импортируйте его снова.")
            try:
                with ZipFile(self.path) as archive, archive.open(self.member) as stream:
                    payload = stream.read(MAX_ENTRY_BYTES + 1)
            except (BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
                raise OpenError("Не удалось прочитать файл внутри ZIP.") from exc
            if len(payload) != self.member.file_size or len(payload) > MAX_ENTRY_BYTES:
                raise OpenError("Размер файла внутри ZIP не совпадает с заявленным.")
        location = Path(PurePosixPath(self.member.filename).name) if self.member else self.path
        if location.suffix.lower() == ".docx":
            from .word import WordDocument

            return WordDocument(location, payload)
        return Document(location, payload=payload)


def fingerprint(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def safe_member(name):
    parts = PurePosixPath(name.replace("\\", "/"))
    return (not parts.is_absolute() and not PureWindowsPath(name).drive
            and ".." not in parts.parts and not any(":" in p for p in parts.parts))


def discover(paths):
    for item in paths:
        path = Path(item).resolve()
        suffix = path.suffix.lower()
        if suffix == ".zip":
            yield from archive_sources(path)
        else:
            reason = "" if suffix in FORMATS else "Формат файла не поддерживается."
            yield Source(path, path.name, reason=reason)


def archive_sources(path):
    try:
        stamp = fingerprint(path)
        if stamp[0] > MAX_ZIP_BYTES:
            raise OpenError("Размер ZIP превышает 192 МБ.")
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                raise OpenError("В ZIP больше 200 записей.")
            if sum(entry.file_size for entry in entries) > MAX_ZIP_BYTES:
                raise OpenError("Распакованный размер ZIP превышает 192 МБ.")
            if not any(not entry.is_dir() for entry in entries):
                raise OpenError("ZIP пуст.")
            for entry in entries:
                if entry.is_dir():
                    continue
                suffix = PurePosixPath(entry.filename).suffix.lower()
                reason = ""
                if not safe_member(entry.filename) or S_ISLNK(entry.external_attr >> 16):
                    reason = "Недопустимый путь или ссылка внутри ZIP."
                elif entry.flag_bits & 1:
                    reason = "Запись ZIP защищена паролем."
                elif suffix == ".zip":
                    reason = "Вложенный ZIP не поддерживается."
                elif suffix not in FORMATS:
                    reason = "Формат файла не поддерживается."
                elif entry.file_size > MAX_ENTRY_BYTES:
                    reason = "Файл внутри ZIP превышает 48 МБ."
                entry_name = entry.filename.replace("\\", "/")
                yield Source(path, f"{path.name} › {entry_name}", entry, stamp, reason)
    except OpenError as exc:
        yield Source(path, path.name, reason=str(exc))
    except (OSError, BadZipFile, UnicodeError, NotImplementedError):
        yield Source(path, path.name, reason="ZIP повреждён, недоступен или защищён паролем.")
