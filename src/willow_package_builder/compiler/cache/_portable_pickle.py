import pickle
from os.path import normpath
from pathlib import Path
from typing import TYPE_CHECKING, override

from willow_package_builder.logging import CompilationError

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import NotImplementedType
    from typing import BinaryIO

    from willow_package_builder.logging import ErrorContextFrame, SourceLocation


def _restore_compilation_error(
    message: str, location: SourceLocation | None, source: Path | None, frames: tuple[ErrorContextFrame, ...]
) -> CompilationError:
    """Reconstruct a diagnostic after its source paths have been relocated."""
    return CompilationError(
        message, location=location, context=str(source) if source is not None else None, frames=frames
    )


class CachePickler(pickle.Pickler):
    """Store source paths relative to the package containing the cache."""

    def __init__(self, file: BinaryIO, *, root: Path) -> None:
        """Initialize serialization relative to the source package directory."""
        super().__init__(file, protocol=pickle.HIGHEST_PROTOCOL)
        self._root = root.resolve()

    @override
    def persistent_id(self, value: object) -> tuple[str, str] | None:
        """Encode paths without recording platform-specific Path classes."""
        if not isinstance(value, Path):
            return None

        if value.is_absolute():
            relative = value.relative_to(self._root, walk_up=True).as_posix()
            return "package-path", relative

        return "relative-path", value.as_posix()

    @override
    def reducer_override(
        self, value: object, /
    ) -> tuple[Callable[..., object], tuple[object, ...]] | NotImplementedType:
        """Preserve diagnostic context paths as relocatable Path objects."""
        if isinstance(value, CompilationError):
            source = Path(value.context) if value.context is not None else None
            return (_restore_compilation_error, (value.args[0], value.location, source, value.frames))

        return NotImplemented


class CacheUnpickler(pickle.Unpickler):
    """Restore cached source paths beneath the current package directory."""

    def __init__(self, file: BinaryIO, *, root: Path) -> None:
        """Initialize deserialization for the receiving source checkout."""
        super().__init__(file)
        self._root = root.resolve()
        self._paths: dict[tuple[str, str], Path] = {}

    @override
    def persistent_load(self, identifier: object) -> Path:
        """Restore a stored path, reusing identical immutable Path objects."""
        match identifier:
            case ("package-path" | "relative-path" as kind, str(text)):
                key = (kind, text)
                cached = self._paths.get(key)
                if cached is not None:
                    return cached

                path = Path(normpath(self._root / text)) if kind == "package-path" else Path(text)
                self._paths[key] = path
                return path

            case _:
                msg = "Invalid source-path identifier in declaration cache"
                raise pickle.UnpicklingError(msg)
