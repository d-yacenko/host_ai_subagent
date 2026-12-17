"""Bounded file operations inside an operator-selected directory on Linux."""

import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
SKIP_DIRS = {"node_modules", "dist", "build", "__pycache__", "venv"}
SKIP_NAMES = {
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
    "secrets.toml",
}
SKIP_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".gguf"}
MAX_FILE_BYTES = 128 * 1024
MAX_SCAN_ENTRIES = 4_000
MAX_LIST_ITEMS = 40


class WorkspaceError(Exception):
    pass


def _visible(name):
    return not (
        name.startswith(".")
        or name.casefold() in SKIP_NAMES | SKIP_DIRS
        or Path(name).suffix.casefold() in SKIP_SUFFIXES
        or any(ord(char) < 32 or char in "\\:" for char in name)
    )


def _segments(path, allow_root):
    if path == "" and allow_root:
        return ()
    parts = path.split("/")
    if any(not part or part in {".", ".."} or not _visible(part) for part in parts):
        raise WorkspaceError(
            "Путь должен указывать на доступный элемент внутри рабочего корня."
        )
    return tuple(parts)


PathArgument = Annotated[str, Field(max_length=400)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Folder(Arguments):
    path: PathArgument = ""


class Search(Folder):
    query: str = Field(min_length=1, max_length=120)


class Read(Arguments):
    path: PathArgument
    from_line: int = Field(default=1, ge=1)
    lines: int = Field(default=80, ge=1, le=120)


_OPERATIONS = {
    "list_folder": (
        Folder,
        "Покажи до 40 видимых элементов каталога. Пустой путь обозначает корень.",
    ),
    "find_files": (Search, "Найди файлы по подстроке относительного имени."),
    "read_lines": (
        Read,
        "Прочитай выбранный диапазон строк текстового файла, нумерация с единицы.",
    ),
}


def tool_schemas():
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": args.model_json_schema(),
            },
        }
        for name, (args, desc) in _OPERATIONS.items()
    ]


class Workspace:
    def __init__(self, path: Path):
        self.root = path.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("workspace must be a directory")
        info = self.root.stat()
        self.identity = (info.st_dev, info.st_ino)

    @contextmanager
    def _directory(self, parts):
        fd = os.open(self.root, DIRECTORY)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != self.identity:
                raise WorkspaceError("Рабочий корень изменился. Перезапустите сеанс.")
            for part in parts:
                child = os.open(part, DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def invoke(self, name, raw):
        if name not in _OPERATIONS:
            return {"error": "Инструмент отсутствует в профиле."}
        if not isinstance(raw, str) or len(raw) > 4000:
            return {"error": "Недопустимый размер аргументов инструмента."}
        schema, _ = _OPERATIONS[name]
        try:
            args = schema.model_validate_json(raw)
            return getattr(self, name)(args)
        except ValidationError:
            return {"error": "Аргументы не соответствуют схеме инструмента."}
        except WorkspaceError as exc:
            return {"error": str(exc)}
        except (OSError, UnicodeError):
            return {"error": "Путь недоступен или файл не является текстом UTF-8."}

    def list_folder(self, args):
        parts = _segments(args.path, allow_root=True)
        with self._directory(parts) as fd, os.scandir(fd) as entries:
            visible = []
            limited = False
            for number, entry in enumerate(entries):
                if number >= MAX_SCAN_ENTRIES or len(visible) >= MAX_LIST_ITEMS:
                    limited = True
                    break
                if _visible(entry.name) and not entry.is_symlink():
                    if entry.is_dir(follow_symlinks=False):
                        visible.append({"name": entry.name, "kind": "directory"})
                    elif entry.is_file(follow_symlinks=False):
                        visible.append({"name": entry.name, "kind": "file"})
        return {
            "entries": sorted(visible, key=lambda item: item["name"]),
            "limited": limited,
        }

    def find_files(self, args):
        folder = _segments(args.path, allow_root=True)
        needle = args.query.casefold()
        directories = [folder]
        matches = []
        scanned = 0
        while directories:
            current = directories.pop()
            try:
                with self._directory(current) as fd, os.scandir(fd) as entries:
                    for entry in entries:
                        scanned += 1
                        if scanned > MAX_SCAN_ENTRIES or len(matches) >= MAX_LIST_ITEMS:
                            return {"paths": sorted(matches), "limited": True}
                        if not _visible(entry.name) or entry.is_symlink():
                            continue
                        parts = (*current, entry.name)
                        path = "/".join(parts)
                        if len(path) > 400:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            directories.append(parts)
                        elif needle in path.casefold() and entry.is_file(
                            follow_symlinks=False
                        ):
                            matches.append(path)
            except OSError:
                if current == folder:
                    raise
        return {"paths": sorted(matches), "limited": False}

    def read_lines(self, args):
        *dirs, filename = _segments(args.path, allow_root=False)
        with self._directory(dirs) as parent:
            fd = os.open(
                filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                    raise WorkspaceError(
                        "Выберите обычный текстовый файл размером до 128 КиБ."
                    )
                data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES or b"\x00" in data:
            raise WorkspaceError("Выберите текстовый файл размером до 128 КиБ.")
        lines = data.decode("utf-8-sig").splitlines()
        start = args.from_line - 1
        if start >= len(lines):
            raise WorkspaceError("Диапазон начинается после конца файла.")
        selected = []
        chars = 0
        for line in lines[start : start + args.lines]:
            if chars + len(line) > 12_000:
                break
            selected.append(line)
            chars += len(line) + 1
        if not selected:
            raise WorkspaceError("Строка превышает лимит результата.")
        return {
            "source": {
                "path": args.path,
                "from_line": start + 1,
                "to_line": start + len(selected),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
            "lines": selected,
            "has_more": start + len(selected) < len(lines),
        }
