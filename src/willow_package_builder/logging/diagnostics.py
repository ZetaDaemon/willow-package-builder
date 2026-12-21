from abc import ABC
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class SourceLocation:
    """A source position, optionally identifying its original file."""

    line: int
    column: int
    source: Path | None = dataclass_field(default=None, kw_only=True)

    def __str__(self) -> str:
        return f"{self.line}:{self.column}"


@dataclass(frozen=True, kw_only=True)
class ErrorContextFrame:
    """One source, description, or property-path segment."""

    source: Path | None = None
    location: SourceLocation | None = None
    label: str | None = None
    field: str | None = None
    index: int | None = None
    source_locations: Mapping[tuple[str | int, ...], SourceLocation] | None = dataclass_field(
        default=None, compare=False, repr=False
    )


_error_context_stack: ContextVar[tuple[ErrorContextFrame, ...]] = ContextVar("error_context_stack", default=())


class WarningCode(StrEnum):
    """Warning category."""

    UNQUALIFIED_CLASS = "unqualified-class"
    SHADOWED_INSTANCE_VARIABLE = "shadowed-instance-variable"
    EXPLICIT_ENUM_SENTINEL = "explicit-enum-sentinel"
    PLACEHOLDER_FUNCTION_BODY = "placeholder-function-body"
    UNSUPPORTED_INTERFACE_COMPILATION = "unsupported-interface-compilation"
    INVALID_REFERENCE_DEFAULT = "invalid-reference-default"
    EXTERNAL_ARCHETYPE_DEFAULTS = "external-archetype-defaults"


class WarningAction(StrEnum):
    """Warning action."""

    WARN = "warn"
    IGNORE = "ignore"
    ERROR = "error"


def _format_context_frames(frames: tuple[ErrorContextFrame, ...]) -> list[str]:
    """Render diagnostic frames in their original nesting order."""
    source: Path | None = None
    source_line: int | None = None
    lines: list[str] = []
    property_path = ""

    def flush_property_path() -> None:
        nonlocal property_path
        if property_path:
            lines.append(property_path)
            property_path = ""

    for frame in frames:
        frame_source = frame.source
        if frame.location is not None and frame.location.source is not None:
            frame_source = frame.location.source

        if frame_source is not None and frame_source != source:
            flush_property_path()
            source = frame_source
            source_line = len(lines)
            lines.append(str(source))

        if frame.location is not None and source is not None and source_line is not None:
            lines[source_line] = f"{source}:{frame.location}"

        if frame.label is not None:
            flush_property_path()
            lines.append(frame.label)

        if frame.field is not None:
            property_path = f"{property_path}.{frame.field}" if property_path else frame.field

        if frame.index is not None:
            property_path += f"[{frame.index}]"

    flush_property_path()
    return lines


class PackageBuilderError(Exception, ABC):
    """Base class for errors collected by the logger."""

    location: SourceLocation | None
    context: str | None
    frames: tuple[ErrorContextFrame, ...]

    def __init__(
        self,
        message: str,
        location: SourceLocation | None = None,
        context: str | None = None,
        *,
        frames: tuple[ErrorContextFrame, ...] | None = None,
    ) -> None:
        super().__init__(message)
        self.location = location
        self.context = context
        self.frames = _error_context_stack.get() if frames is None else frames

    def __str__(self) -> str:
        frames = self.frames

        # Preserve explicit source arguments while callers are migrated.
        if self.context is not None:
            frames = (*frames, ErrorContextFrame(source=Path(self.context), location=self.location))
        elif self.location is not None:
            frames = (*frames, ErrorContextFrame(location=self.location))

        lines = _format_context_frames(frames)

        if self.location is not None and not any(frame.source is not None for frame in frames):
            lines.insert(0, str(self.location))

        lines.append(super().__str__())
        return "\n".join(lines)


class CompilationError(PackageBuilderError):
    """An error in the source being compiled."""


class ConfigError(PackageBuilderError):
    """An error in the package configuration."""


class ObjectDefinitionError(PackageBuilderError):
    """An error in the object definition."""


class ValueBuildError(PackageBuilderError):
    """Supplied property data cannot be converted to its declared type."""


class UnknownPropertyError(CompilationError):
    """A property or struct field could not be found."""


class UnsupportedFeatureError(PackageBuilderError, NotImplementedError):
    """An unsupported feature whose declaration context has been attached."""
