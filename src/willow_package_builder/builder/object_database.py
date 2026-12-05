from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from willow_package_builder.upackage import ReferencePath


@dataclass(frozen=True)
class ObjectRecord:
    """An exported object's logical path and actual class."""

    path: ReferencePath
    class_path: ReferencePath


@dataclass
class ObjectDatabase:
    """Export inventories belonging to packages in this build."""

    _packages: dict[Path, dict[ReferencePath, ObjectRecord]] = field(
        default_factory=dict, init=False
    )

    def register_package(self, directory: Path, objects: Iterable[ObjectRecord]) -> None:
        """Register a complete inventory after building or restoring a package."""
        self._packages[directory] = {obj.path: obj for obj in objects}

    def lookup(self, directory: Path, path: ReferencePath) -> ObjectRecord | None:
        """Look up an object within one owning package."""
        objects = self._packages.get(directory)
        if objects is None:
            return None

        return objects.get(path)

    def inventory(self, directory: Path) -> tuple[ObjectRecord, ...]:
        """Read a registered package's complete inventory."""
        return tuple(self._packages[directory].values())
