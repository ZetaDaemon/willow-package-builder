from collections.abc import Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, overload

from .diagnostics import (
    ErrorContextFrame,
    PackageBuilderError,
    SourceLocation,
    UnsupportedFeatureError,
    _error_context_stack,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


def _yaml_location(
    frames: tuple[ErrorContextFrame, ...], field: str | None, index: int | None
) -> SourceLocation | None:
    """Find the closest YAML node matching the active property path."""
    reversed_parts: list[str | int] = []

    for frame in reversed(frames):
        if frame.index is not None:
            reversed_parts.append(frame.index)
        if frame.field is not None:
            reversed_parts.append(frame.field.casefold())

        if frame.source_locations is not None:
            parts = list(reversed(reversed_parts))
            if field is not None:
                parts.append(field.casefold())
            if index is not None:
                parts.append(index)

            path = tuple(parts)
            while True:
                location = frame.source_locations.get(path)
                if location is not None:
                    return location
                if not path:
                    return None
                path = path[:-1]

        # A different source boundary must not inherit another file's map.
        if frame.source is not None:
            return None

    return None


@overload
def error_context(
    *,
    source: Path,
    location: SourceLocation | None = None,
    source_locations: Mapping[tuple[str | int, ...], SourceLocation] | None = None,
) -> AbstractContextManager[None]: ...
@overload
def error_context(*, location: SourceLocation) -> AbstractContextManager[None]: ...
@overload
def error_context(*, label: str) -> AbstractContextManager[None]: ...
@overload
def error_context(
    *, field: str, index: int | None = None, location: SourceLocation | None = None
) -> AbstractContextManager[None]: ...
@overload
def error_context(
    *, index: int, location: SourceLocation | None = None
) -> AbstractContextManager[None]: ...
def error_context(
    *,
    source: Path | None = None,
    location: SourceLocation | None = None,
    label: str | None = None,
    field: str | None = None,
    index: int | None = None,
    source_locations: Mapping[tuple[str | int, ...], SourceLocation] | None = None,
) -> AbstractContextManager[None]:
    if location is None and source is None and (field is not None or index is not None):
        location = _yaml_location(_error_context_stack.get(), field, index)

    frame = ErrorContextFrame(
        source=source,
        location=location,
        label=label,
        field=field,
        index=index,
        source_locations=source_locations,
    )
    return _error_context(frame)


@contextmanager
def _error_context(frame: ErrorContextFrame) -> Generator[None]:
    frames = _error_context_stack.get()
    token = _error_context_stack.set((*frames, frame))

    try:
        yield
    except PackageBuilderError as error:
        if not error.frames:
            error.frames = _error_context_stack.get()
        raise
    except NotImplementedError as error:
        msg = str(error)
        raise UnsupportedFeatureError(msg) from error
    finally:
        _error_context_stack.reset(token)
