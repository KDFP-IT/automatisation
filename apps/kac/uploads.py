"""Sequential, retryable file uploads into a private job directory."""
import os
from pathlib import Path
import re
import shutil
import time

from kac_names import SECTION_NAME


WINDOWS_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)


def upload_path(name):
    parts = name.split("/")
    if len(parts) not in (2, 3, 4) or any(
        not part or part in {".", ".."} or part[-1] in ". " or len(part) > 160
        or re.search(r'[<>:"\\|?*\x00-\x1f]', part) or WINDOWS_RESERVED.match(part)
        for part in parts
    ):
        raise ValueError("Проверьте имена папок и файлов КП.")
    folder, filename = parts[-2:]
    section = SECTION_NAME.fullmatch(folder)
    if section is None or not filename.lower().endswith(".pdf"):
        raise ValueError("КП должны лежать в папках разделов.")
    return int(section[1]), folder, filename, "/".join(parts[:-1])


class Upload:
    def __init__(self, folder: Path, owner, count, *, action="assemble", pages="", original=False):
        self.revision = None
        self.label = ""
        self.batch = []
        self.action = action
        self.pages = pages
        self.original = original
        self.folder = folder
        self.owner = owner
        self.count = count
        self.touched = time.time()
        self.next_file = 0
        self.offset = 0
        self.current = None
        self.sections = {}
        self.section_paths = {}
        self.names = set()

    def append(self, index, offset, total, kind, name, stream):
        if min(index, offset, total) < 0 or index >= self.count or offset > total:
            raise ValueError("Неверная позиция файла.")
        if index < self.next_file:
            return  # Response to an already completed file was lost.
        if index != self.next_file:
            raise ValueError("Нарушена последовательность файлов.")
        identity = (kind, name, total)
        if self.current is not None and identity != self.current:
            raise ValueError("Во время загрузки изменился файл.")
        if offset < self.offset:
            return  # Only acknowledged, sequential chunks are retried by the client.
        if offset != self.offset:
            raise ValueError("Пропущена часть файла.")
        if self.action != "assemble":
            expected = "book" if index == 0 and not self.revision else "replacement"
            word = self.action == "inspect" and name.lower().endswith(".docx")
            excel = self.action == "batch" and self.batch[index].get("summary")
            if excel:
                if kind != "xlsx" or not name.lower().endswith(".xlsx") or not total:
                    raise ValueError("Для сводной таблицы выберите непустой XLSX.")
            elif kind != expected or not (word or name.lower().endswith(".pdf")) or not total:
                raise ValueError("Для правки страниц выберите непустые PDF в указанном порядке.")
            target = self.folder / (expected + (".docx" if word else ".pdf"))
            if expected == "replacement":
                self.label = Path(name.replace(chr(92), "/")).name[:200]
                if self.action == "batch":
                    edit = self.batch[index]
                    edit["label"] = self.label
                    target = self.folder / ("summary.xlsx" if excel else edit["file"])
        elif kind == "docx" and index == 0 and name.lower().endswith(".docx"):
            target = self.folder / "source.docx"
        elif kind == "xlsx" and name.lower().endswith(".xlsx"):
            target = self.folder / "summary.xlsx"
            if offset == 0 and target.exists() and self.current is None:
                raise ValueError("Можно загрузить только одну сводную таблицу XLSX.")
        elif kind == "offer":
            section, directory, filename, relative = upload_path(name)
            if self.section_paths.get(section, relative) != relative:
                raise ValueError(f"Загружены две папки для раздела {section}.")
            if (section, filename.casefold()) in self.names:
                raise ValueError(f"В разделе {section} повторяется файл «{filename}».")
            target = self.folder / "offers" / directory / filename
        else:
            raise ValueError("Проверьте тип файла КАЦ.")

        size = stream.seek(0, os.SEEK_END)
        stream.seek(0)
        if offset + size > total or (not size and total):
            raise ValueError("Неверная длина части файла.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("r+b" if offset else "wb") as output:
            output.seek(offset)
            shutil.copyfileobj(stream, output)
            output.truncate()
        self.current = identity
        self.offset += size
        if self.offset == total:
            if kind == "offer":
                self.section_paths[section] = relative
                self.sections[section] = directory
                self.names.add((section, filename.casefold()))
            self.next_file += 1
            self.offset = 0
            self.current = None


def parse_edits(rows, total):
    """Expand deletion lists, retaining the original upload order for other rows."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("Укажите от 1 до 100 действий.")
    edits, files = [], []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.get("action") not in ("replace", "insert", "delete"):
            raise ValueError(f"Действие {index}. Выберите способ правки.")
        action = row["action"]
        summary = row.get("summary") is True
        if summary and (action == "delete" or any(e.get("summary") for e in edits)):
            raise ValueError("За один запуск можно добавить или заменить одну сводную таблицу.")
        insertion = row.get("insertion", "auto") if action == "insert" else "auto"
        pages = row.get("pages")
        if insertion not in ("auto", "continue", "new") or not isinstance(pages, str):
            raise ValueError(f"Действие {index}. Проверьте параметры.")
        for part in pages.split(","):
            match = re.fullmatch(r"([1-9]\d{0,5})(?:\s*[-–—]\s*([1-9]\d{0,5}))?", part.strip())
            if not match or (action != "delete" and "," in pages) or (action == "insert" and match[2]):
                raise ValueError(f"Действие {index}. Укажите один лист для вставки, диапазон для замены или список для удаления.")
            first, last = int(match[1]), int(match[2] or match[1])
            if not first <= last <= total:
                raise ValueError(f"Действие {index}. Укажите страницы от 1 до {total} в порядке возрастания.")
            edit = dict(index=index, first=first, last=last, action=action, insertion=insertion, label="")
            if action != "delete":
                edit["file"] = f"replacement-{len(files)}.pdf"
                if summary:
                    edit.update(summary=True, original=row.get("original") is True)
                files.append(edit)
            edits.append(edit)
    edits.sort(key=lambda e: e["first"])
    for prev, cur in zip(edits, edits[1:]):
        if cur["first"] <= prev["last"]:
            raise ValueError(f"Страница {cur['first']} указана дважды. Проверьте действия {prev['index']} и {cur['index']}.")
    if sum(e["last"] - e["first"] + 1 for e in edits if e["action"] == "delete") == total:
        raise ValueError("Оставьте хотя бы одну страницу КАЦ.")
    return edits, files
