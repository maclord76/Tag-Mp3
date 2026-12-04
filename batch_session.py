import json
from dataclasses import asdict, dataclass, field

from PySide6.QtCore import QIODevice, QSaveFile


@dataclass(frozen=True)
class BatchOptions:
    timeout: int
    force_tags: bool
    process_genres: bool
    process_styles: bool
    process_covers: bool
    process_ratings: bool
    replace_covers: bool


@dataclass
class BatchSession:
    files: list
    options: BatchOptions
    statuses: list
    next_index: int = 0
    totals: tuple = (0, 0, 0, 0, 0, 0)
    discogs: dict = field(default_factory=dict)

    @classmethod
    def create(cls, files, options):
        return cls(files, options, [["En attente"] * 3 for _ in files])

    @classmethod
    def load(cls, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if data.pop("version") != 1:
            raise ValueError("Format de session inconnu.")
        data["options"] = BatchOptions(**data["options"])
        session = cls(**data)
        if not (0 <= session.next_index < len(session.files) == len(session.statuses)):
            raise ValueError("Progression de session incohérente.")
        return session

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"version": 1, **asdict(self)}, ensure_ascii=False).encode("utf-8")
        output = QSaveFile(str(path))
        if not output.open(QIODevice.WriteOnly):
            raise OSError(output.errorString())
        if output.write(data) != len(data):
            output.cancelWriting()
            raise OSError(output.errorString())
        if not output.commit():
            raise OSError(output.errorString())
