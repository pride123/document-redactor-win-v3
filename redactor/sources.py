"""Index archives and open entries in memory, without extracting any path."""
from dataclasses import dataclass, replace
from hashlib import sha256
from os import walk
from shutil import disk_usage
from tempfile import gettempdir
from pathlib import Path, PurePosixPath, PureWindowsPath
from stat import S_ISLNK
from zipfile import BadZipFile, ZipFile

from .document import Document, OpenError, SUPPORTED, read_source

FORMATS = (*SUPPORTED, ".docx", ".xlsx")
MAX_QUEUE = 1000
MIN_FREE = 64 * 1024 * 1024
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

    @property
    def suffix(self):
        return PurePosixPath(self.member.filename).suffix.casefold() if self.member else self.path.suffix.casefold()

    def open(self):
        if self.reason:
            raise OpenError(self.reason)
        payload = None
        if self.stamp is not None and fingerprint(self.path) != self.stamp:
            raise OpenError("Исходник изменился. Импортируйте его снова.")
        if self.member is not None:
            try:
                with ZipFile(self.path) as archive, archive.open(self.member) as stream:
                    payload = stream.read(MAX_ENTRY_BYTES + 1)
            except (BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
                raise OpenError("Не удалось прочитать файл внутри ZIP.") from exc
            if len(payload) != self.member.file_size or len(payload) > MAX_ENTRY_BYTES:
                raise OpenError("Размер файла внутри ZIP не совпадает с заявленным.")
        else:
            payload = read_source(self.path)
        if self.stamp is not None and fingerprint(self.path) != self.stamp:
            raise OpenError("Исходник изменился во время чтения.")
        location = Path(PurePosixPath(self.member.filename).name) if self.member else self.path
        digest = sha256(payload).digest()
        if self.suffix == ".docx":
            from .word import WordDocument

            document = WordDocument(location, payload)
        elif self.suffix == ".xlsx":
            from .sheet import SheetDocument

            document = SheetDocument(location, payload)
        else:
            document = Document(location, payload=payload)
        document.signature = digest
        return document


def fingerprint(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def safe_member(name):
    parts = PurePosixPath(name.replace("\\", "/"))
    return (not parts.is_absolute() and not PureWindowsPath(name).drive
            and ".." not in parts.parts and not any(":" in p for p in parts.parts))


def check_space(path=None, required=MIN_FREE):
    root = Path(path or gettempdir()).resolve()
    if disk_usage(root).free < required:
        raise OpenError("Недостаточно места на диске для обработки.")


def paths_in(path):
    if not path.is_dir():
        yield path, path.name
        return
    for folder, directories, names in walk(path, followlinks=False):
        root = Path(folder)
        directories[:] = sorted(name for name in directories
                                if not (root / name).is_symlink() and not (root / name).is_junction())
        for name in sorted(names):
            current = root / name
            if not current.is_symlink():
                yield current, f"{path.name} › {current.relative_to(path).as_posix()}"


def discover(paths):
    check_space()
    total = 0
    for item in paths:
        path = Path(item).resolve()
        for child, label in paths_in(path):
            if child.suffix.casefold() == ".zip":
                found = (replace(source, name=label + source.name[len(child.name):])
                         for source in archive_sources(child))
            else:
                reason = "" if child.suffix.casefold() in FORMATS else "Формат файла не поддерживается."
                try:
                    stamp = fingerprint(child) if not reason else None
                except OSError:
                    stamp, reason = None, "Файл недоступен."
                found = iter((Source(child, label, stamp=stamp, reason=reason),))
            for source in found:
                if total >= MAX_QUEUE:
                    yield Source(path, "Оставшиеся файлы", reason="Достигнут лимит в 1000 файлов за импорт.")
                    return
                yield source
                total += 1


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
