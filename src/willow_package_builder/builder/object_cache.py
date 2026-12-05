import json
from typing import TYPE_CHECKING, cast

from willow_package_builder.builder.object_database import ObjectRecord
from willow_package_builder.upackage import ReferencePath

if TYPE_CHECKING:
    from pathlib import Path

OBJECT_CACHE_VERSION = 1


def read_object_inventory(path: Path, fingerprint: str) -> tuple[ObjectRecord, ...] | None:
    """Read a matching inventory, returning None if it needs rebuilding."""
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None

        data = cast("dict[str, object]", raw)
        if data.get("version") != OBJECT_CACHE_VERSION or data.get("fingerprint") != fingerprint:
            return None

        raw_objects = data.get("objects")
        if not isinstance(raw_objects, list):
            return None

        records: list[ObjectRecord] = []
        seen: set[ReferencePath] = set()

        for raw_record in cast("list[object]", raw_objects):
            if not isinstance(raw_record, dict):
                return None

            record = cast("dict[str, object]", raw_record)
            object_path = record.get("path")
            class_path = record.get("class")

            if not isinstance(object_path, str) or not isinstance(class_path, str):
                return None

            reference = ReferencePath(object_path)
            object_class = ReferencePath(class_path)

            if (
                reference.is_none()
                or object_class.is_none()
                or object_class.outer is None
                or reference in seen
            ):
                return None

            seen.add(reference)
            records.append(ObjectRecord(reference, object_class))

        return tuple(records)

    except OSError, UnicodeError, ValueError:
        return None


def write_object_inventory(path: Path, fingerprint: str, objects: tuple[ObjectRecord, ...]) -> None:
    """Save WPB's export inventory separately from the loader manifest."""
    data = {
        "version": OBJECT_CACHE_VERSION,
        "fingerprint": fingerprint,
        "objects": [{"path": str(obj.path), "class": str(obj.class_path)} for obj in objects],
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
