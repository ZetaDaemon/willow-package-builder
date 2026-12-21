from __future__ import annotations

import re
import struct
from abc import ABC, abstractmethod
from contextlib import nullcontext
from dataclasses import dataclass, field
from enum import IntFlag
from typing import TYPE_CHECKING, Literal, overload, override
from uuid import UUID, uuid4
from warnings import deprecated

from willow_package_builder.logging import ObjectDefinitionError, SourceLocation, ValueBuildError, error_context

from .compression import COMPRESSION_CHUNK_SIZE, compress_chunk

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

PACKAGE_SIGNATURE = 0x9E2A83C1


# fmt: off
class NameEntryFlags(IntFlag):
    """NameEntryFlags."""

    NONE            = 0x0

    TAG_EXPORT      = 0x1000000000
    LOAD_FOR_CLIENT = 0x1000000000000
    LOAD_FOR_SERVER = 0x2000000000000
    LOAD_FOR_EDITOR = 0x4000000000000

    DEFAULT = TAG_EXPORT | LOAD_FOR_CLIENT | LOAD_FOR_SERVER | LOAD_FOR_EDITOR


class ObjectFlags(IntFlag):
    """ObjectFlags."""

    NONE                 = 0x0

    PROTECTED            = 0x100
    CLASS_DEFAULT_OBJECT = 0x200
    ARCHETYPE_OBJECT     = 0x400
    ROOT_SET             = 0x4000
    PUBLIC               = 0x400000000
    DISREGARD_GC         = 0x8000000000
    PER_OBJECT_LOCALIZED = 0x10000000000
    TRANSIENT            = 0x400000000000
    LOAD_FOR_CLIENT      = 0x1000000000000
    LOAD_FOR_SERVER      = 0x2000000000000
    LOAD_FOR_EDITOR      = 0x4000000000000
    STANDALONE           = 0x8000000000000
    NOT_FOR_CLIENT       = 0x10000000000000
    NOT_FOR_SERVER       = 0x20000000000000
    NOT_FOR_EDITOR       = 0x40000000000000
    NATIVE               = 0x400000000000000

    LOAD_CONTEXT         = LOAD_FOR_CLIENT | LOAD_FOR_SERVER | LOAD_FOR_EDITOR
    DEFAULT_EXPORT       = LOAD_CONTEXT
    PUBLIC_EXPORT        = DEFAULT_EXPORT | PUBLIC
    CLASS_EXPORT         = PUBLIC_EXPORT | STANDALONE
    CDO_EXPORT           = PUBLIC_EXPORT | CLASS_DEFAULT_OBJECT


# fmt: on


class ExportFlags(IntFlag):
    """ExportFlags."""

    NONE = 0

    FORCED_EXPORT = 0x00000001


class PackageFlags(IntFlag):
    """PackageFlags."""

    NONE = 0

    ALLOW_DOWNLOAD = 0x00000001
    COOKED = 0x00000008
    CONTAINS_SCRIPT = 0x00200000
    STRIPPED_SOURCE = 0x40000000
    STORE_COMPRESSED = 0x02000000


class CompressionFlags(IntFlag):
    """CompressionFlags."""

    NONE = 0
    LZO = 0x02


@dataclass(init=False, eq=False, frozen=True)
class Name:
    """String with case insensitive comparisons."""

    name: str
    _comparison_key: str = field(init=False, repr=False)

    def __init__(self, name: str) -> None:
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "_comparison_key", name.casefold())

    @override
    def __hash__(self) -> int:
        return hash(self._comparison_key)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Name):
            return NotImplemented
        return self._comparison_key == other._comparison_key

    @override
    def __str__(self) -> str:
        return self.name

    @override
    def __repr__(self) -> str:
        return str(self)

    def __deepcopy__(self, memo: dict[int, object]) -> Name:  # noqa: D105
        return self

    def is_none(self) -> bool:
        """Check if the value is none."""
        return self._comparison_key == "none"


UINT8_MAX = (1 << 8) - 1
INT32_MAX = (1 << 31) - 1


@dataclass(init=False, eq=False, frozen=True)
class FName:
    """FName."""

    name: Name
    number: int = 0

    @overload
    def __init__(self, name: str) -> None: ...
    @overload
    def __init__(self, name: Name, number: int = 0) -> None: ...
    def __init__(self, name: Name | str, number: int = 0) -> None:
        if isinstance(name, str):
            name, number = FName._split_str_to_name_number(name)

        object.__setattr__(self, "name", name)
        object.__setattr__(self, "number", number)

    @staticmethod
    def _split_str_to_name_number(value: str) -> tuple[Name, int]:
        name = value
        number = 0
        base, separator, suffix = value.rpartition("_")
        if (
            separator
            and base
            and suffix.isascii()
            and suffix.isdecimal()
            and (suffix == "0" or not suffix.startswith("0"))
        ):
            number = int(suffix) + 1
            if number > INT32_MAX:
                raise ValueError
            name = base
        return Name(name), number

    @override
    def __str__(self) -> str:
        if self.number == 0:
            return str(self.name)

        return f"{self.name}_{self.number - 1}"

    @override
    def __repr__(self) -> str:
        return str(self)

    def __deepcopy__(self, memo: dict[int, object]) -> FName:  # noqa: D105
        return self

    @override
    def __hash__(self) -> int:
        return hash((self.name, self.number))

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FName):
            return NotImplemented
        return self.name == other.name and self.number == other.number

    def __contains__(self, other: str) -> bool:  # noqa: D105
        return other in str(self)

    # So a list of names can be sorted.
    def __lt__(self, other: FName) -> bool:  # noqa: D105
        return str(self) < str(other)

    def serialize(self, package: Package) -> bytes:
        """Convert to 8 bytes."""
        return struct.pack("<ii", package.name_index(self.name), self.number)

    def is_none(self) -> bool:
        """Check if the name is none."""
        return self.number == 0 and self.name.is_none()


@dataclass(init=False, eq=False, frozen=True)
class ReferencePath:
    """Path to a UObject or ExternalReference."""

    name: FName
    outer: ReferencePath | None
    _comparison_key: str = field(init=False, repr=False)

    @overload
    def __init__(self) -> None: ...
    @overload
    def __init__(self, name: str | Name | FName | list[FName]) -> None: ...
    @overload
    def __init__(self, name: str | Name | FName, outer: ReferencePath | None) -> None: ...
    def __init__(self, name: str | Name | FName | list[FName] = "None", outer: ReferencePath | None = None) -> None:

        if isinstance(name, str):
            segments = re.split(r"[:.]", name)

            if any(not segment for segment in segments):
                msg = f"Path contains an empty segment: {name!r}"
                raise ValueError(msg)

            *parents, last = segments
            for segment in parents:
                outer = ReferencePath(FName(segment), outer)

            name = FName(last)

        if isinstance(name, list):
            *parents, last = name
            for segment in parents:
                outer = ReferencePath(segment, outer)

            name = last

        if isinstance(name, Name):
            name = FName(name)

        object.__setattr__(self, "name", name)
        object.__setattr__(self, "outer", outer)

        if outer is not None and outer.is_none():
            msg = "Outer cannot be a null ReferencePath; omit it for a root path"
            raise ValueError(msg)

        key = str(name).casefold()
        if outer is not None:
            key = f"{outer._comparison_key}.{key}"

        object.__setattr__(self, "_comparison_key", key)

    @override
    def __hash__(self) -> int:
        return hash(self._comparison_key)

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ReferencePath):
            return NotImplemented

        return self._comparison_key == other._comparison_key

    @override
    def __str__(self) -> str:
        s = str(self.name)
        if self.outer is not None and not self.outer.is_none():
            s = f"{self.outer}.{s}"

        return s

    @override
    def __repr__(self) -> str:
        return str(self)

    def __deepcopy__(self, memo: dict[int, object]) -> ReferencePath:  # noqa: D105
        return self

    def __add__(self, other: Name | FName | ReferencePath) -> ReferencePath:
        if isinstance(other, ReferencePath):
            if self.is_none():
                return ReferencePath(str(other))
            if other.is_none():
                return ReferencePath(str(self))
            return ReferencePath(f"{self}.{other}")

        if self.is_none():
            return ReferencePath(other)
        return ReferencePath(other, self)

    # So a list of ReferencePaths can be sorted.
    def __lt__(self, other: ReferencePath) -> bool:  # noqa: D105
        return str(self) < str(other)

    def is_none(self) -> bool:
        """Check if the path is none."""
        return self.outer is None and self.name.is_none()

    def serialize(self, package: Package) -> bytes:
        """Serialize the referenced object's package index into 4 bytes."""
        index = 0 if self.is_none() else package.object_index(package.lookup_object_by_path(self))
        return struct.pack("<i", index)

    @overload
    def split(self, require_outer: Literal[True]) -> tuple[ReferencePath, FName]: ...
    @overload
    def split(self) -> tuple[ReferencePath | None, FName]: ...
    def split(self, require_outer: bool = False) -> tuple[ReferencePath | None, FName]:
        """Split into outer and name."""
        if require_outer:
            return self.get_outer(), self.name
        return self.outer, self.name

    def full_split(self) -> tuple[FName, ...]:
        """Split an entire reference path into names."""
        if self.outer is not None:
            return (*self.outer.full_split(), self.name)
        return (self.name,)

    @property
    def base(self) -> FName:
        """Get the outermost FName."""
        if self.outer is not None:
            return self.outer.base
        return self.name

    def get_outer(self) -> ReferencePath:
        """Get the outer path, raise an error if missing."""
        outer = self.outer
        if outer is not None:
            return outer

        msg = f"Expected a qualified path, got {self}"
        raise ValueError(msg)


@dataclass(eq=False)
class ExternalReference:
    """ExternalReference."""

    name: FName
    class_package: FName
    class_name: FName
    outer: ReferencePath = field(default_factory=ReferencePath)

    def serialize(self, package: Package) -> bytes:
        """Convert to bytes."""
        return (
            self.class_package.serialize(package)
            + self.class_name.serialize(package)
            + self.outer.serialize(package)
            + self.name.serialize(package)
        )

    def reference(self) -> ReferencePath:
        return self.outer + self.name


class ObjectPayload(ABC):
    """Serialized UObject data with a network index supplied by concrete payloads."""

    net_index: int

    @abstractmethod
    def serialize(self, package: Package) -> bytes:
        """Convert to bytes."""

    def serialize_at(self, package: Package, payload_offset: int | None) -> bytes:  # noqa: ARG002
        """Serialize a payload with an optional final file offset."""
        return self.serialize(package)


@dataclass(eq=False)
class UObject:
    """UObject."""

    name: FName
    flags: ObjectFlags
    outer: ReferencePath = field(default_factory=ReferencePath)
    object_class: ReferencePath = field(default_factory=ReferencePath)
    super_object: ReferencePath = field(default_factory=ReferencePath)
    archetype: ReferencePath = field(default_factory=ReferencePath)

    payload: ObjectPayload | None = None
    dependencies: list[ReferencePath] = field(default_factory=list)
    export_flags: ExportFlags = ExportFlags.NONE
    generation_net_object_counts: tuple[int, ...] = field(default=(), kw_only=True)
    package_guid: UUID = field(default_factory=lambda: UUID(int=0), kw_only=True)
    package_flags: PackageFlags = field(default=PackageFlags.NONE, kw_only=True)
    source: Path | None = field(default=None, kw_only=True, repr=False)
    source_location: SourceLocation | None = field(default=None, kw_only=True, repr=False)
    source_locations: Mapping[tuple[str | int, ...], SourceLocation] | None = field(
        default=None, kw_only=True, repr=False
    )

    def serialize(self, package: Package, payload_size: int, payload_offset: int) -> bytes:
        """Serialize an export-table record and its originating package metadata."""
        return (
            self.object_class.serialize(package)
            + self.super_object.serialize(package)
            + self.outer.serialize(package)
            + self.name.serialize(package)
            + self.archetype.serialize(package)
            + struct.pack("<Qii", int(self.flags), payload_size, payload_offset)
            + struct.pack("<I", int(self.export_flags))
            + struct.pack("<i", len(self.generation_net_object_counts))
            + b"".join(struct.pack("<i", count) for count in self.generation_net_object_counts)
            + self.package_guid.bytes_le
            + struct.pack("<I", int(self.package_flags))
        )

    def serialize_dependencies(self, package: Package) -> bytes:
        return struct.pack("<i", len(self.dependencies)) + b"".join(obj.serialize(package) for obj in self.dependencies)

    def reference(self) -> ReferencePath:
        return self.outer + self.name


@dataclass
class PackageFormat:
    """PackageFormat."""

    version: int
    license_version: int
    engine_version: int
    cooker_version: int


@dataclass(frozen=True)
class CompressedChunk:
    """Map a logical uncompressed package range to its compressed file range."""

    uncompressed_offset: int
    uncompressed_size: int
    compressed_offset: int
    compressed_size: int

    def serialize(self) -> bytes:
        """Serialize the four signed 32-bit fields in a package chunk record."""
        return struct.pack(
            "<iiii", self.uncompressed_offset, self.uncompressed_size, self.compressed_offset, self.compressed_size
        )


@dataclass
class PackageLayout:
    """PackageLayout."""

    names_offset: int
    imports_offset: int
    exports_offset: int
    dependencies_offset: int
    payload_offset: int


@dataclass
class Package:
    """Package."""

    name: FName
    format: PackageFormat
    flags: PackageFlags

    guid: UUID = field(default_factory=uuid4)
    net_object_count: int = field(default=0, kw_only=True)

    _exports: list[UObject] = field(default_factory=list)
    _imports: list[ExternalReference] = field(default_factory=list)

    _object_map: dict[ReferencePath, UObject | ExternalReference] = field(default_factory=dict, init=False, repr=False)
    _names: list[Name] | tuple[Name, ...] = field(default_factory=list)
    _name_indices: dict[Name, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:  # noqa: D105
        for index, name in enumerate(self._names):
            self._name_indices.setdefault(name, index)

    def add_name(self, name: Name | FName) -> None:
        """Register a name, preserving its first spelling and index."""
        if isinstance(self._names, tuple):
            msg = "Cannot add a name after name-table serialization."
            raise RuntimeError(msg)  # noqa: TRY004

        if isinstance(name, FName):
            name = name.name

        if name not in self._name_indices:
            self._name_indices[name] = len(self._names)
            self._names.append(name)

    def add_import(self, obj: ExternalReference) -> ReferencePath:
        """Add an import."""
        key = obj.reference()
        existing = self._object_map.get(key)

        if existing is obj:
            return key
        if existing is not None:
            emsg = f"Object already registered: {key}"
            raise ValueError(emsg)

        self.add_name(obj.name)
        self.add_name(obj.class_package)
        self.add_name(obj.class_name)

        self._imports.append(obj)
        self._object_map[key] = obj
        return key

    def add_export(self, obj: UObject) -> ReferencePath:
        """Add an export."""
        key = obj.reference()
        existing = self._object_map.get(key)

        if existing is obj:
            return key
        if existing is not None:
            emsg = f"Object already registered: {key}"
            raise ValueError(emsg)

        self.add_name(obj.name)

        self._exports.append(obj)
        self._object_map[key] = obj
        return key

    def name_index(self, name: Name) -> int:
        """Get or register a name's index."""
        index = self._name_indices.get(name)
        if index is not None:
            return index

        if isinstance(self._names, tuple):
            msg = f"Name table is finalized; name is not registered: {name}"
            raise ValueError(msg)  # noqa: TRY004

        self.add_name(name)
        return self._name_indices[name]

    def lookup_object_by_path(self, path: ReferencePath) -> UObject | ExternalReference:
        """Lookup an object by the path."""
        return self._object_map[path]

    @overload
    @deprecated("Use ReferencePath.serialize() instead")
    def object_index(self, obj: ReferencePath) -> int: ...
    @overload
    def object_index(self, obj: UObject | ExternalReference | None) -> int: ...
    def object_index(self, obj: UObject | ExternalReference | ReferencePath | None) -> int:
        """Lookup the index of an object for serialization."""
        if obj is None:
            return 0
        if isinstance(obj, ReferencePath):
            obj = self.lookup_object_by_path(obj)
        if isinstance(obj, UObject):
            return self._exports.index(obj) + 1
        return (self._imports.index(obj) + 1) * -1

    def serialize_names(self) -> bytes:
        """Convert all names to bytes."""
        if isinstance(self._names, list):
            self._names = tuple(self._names)
        return b"".join(
            serialize_fstring(name) + struct.pack("<Q", int(NameEntryFlags.DEFAULT)) for name in self._names
        )

    def serialize_imports(self) -> bytes:
        """Convert all imports to bytes."""
        entries = [obj.serialize(self) for obj in self._imports]

        return b"".join(entries)

    def serialize_payloads(self, data_offset: int | None = None) -> list[bytes]:
        """Serialize payloads in export-table order using optional file offsets."""
        payloads: list[bytes] = []

        for obj in self._exports:
            err_context = (
                error_context(source=obj.source, location=obj.source_location, source_locations=obj.source_locations)
                if obj.source is not None
                else nullcontext()
            )

            with err_context, error_context(label=f"Serializing object {obj.reference()}"):
                if obj.payload is None:
                    msg = f"Object has no payload: {obj.reference()}"
                    raise ValueError(msg)

                try:
                    payload = obj.payload.serialize_at(self, data_offset)
                except ValueBuildError as error:
                    msg = error.args[0]
                    raise ObjectDefinitionError(
                        msg, location=error.location, context=error.context, frames=error.frames
                    ) from error

            payloads.append(payload)

            if data_offset is not None:
                data_offset += len(payload)

        return payloads

    def serialize_exports(self, payloads: list[bytes], data_offset: int) -> bytes:
        """Convert all exports to bytes."""
        if len(payloads) != len(self._exports):
            msg = "Each export must have one serialized payload"
            raise ValueError(msg)

        entries: list[bytes] = []

        for obj, payload in zip(self._exports, payloads, strict=True):
            entry = obj.serialize(self, len(payload), data_offset)
            entries.append(entry)
            data_offset += len(payload)

        return b"".join(entries)

    def serialize_dependencies(self) -> bytes:
        return b"".join(obj.serialize_dependencies(self) for obj in self._exports)

    def serialize_header(
        self,
        layout: PackageLayout,
        *,
        compression_flags: CompressionFlags = CompressionFlags.NONE,
        chunks: tuple[CompressedChunk, ...] = (),
    ) -> bytes:
        """Serialize the package summary and optional compression chunk table."""
        export_count = len(self._exports)
        import_count = len(self._imports)
        name_count = len(self._names)
        package_flags = self.flags
        if chunks:
            package_flags |= PackageFlags.STORE_COMPRESSED
        else:
            package_flags &= ~PackageFlags.STORE_COMPRESSED

        return (
            struct.pack("<IHH", PACKAGE_SIGNATURE, self.format.version, self.format.license_version)
            + struct.pack("<i", layout.payload_offset)  # Total header size.
            + serialize_fstring("None")  # Folder name, not package identity.
            + struct.pack("<I", int(package_flags))
            + struct.pack(
                "<iiiiii",
                name_count,
                layout.names_offset,
                export_count,
                layout.exports_offset,
                import_count,
                layout.imports_offset,
            )
            + struct.pack("<i", layout.dependencies_offset)
            + struct.pack(
                "<iiii",
                layout.payload_offset,  # Empty import/export GUID section.
                0,  # Import GUID count.
                0,  # Export GUID count.
                0,  # No thumbnail table.
            )
            + self.guid.bytes_le
            + struct.pack("<i", 1)  # One generation record.
            + struct.pack("<iii", export_count, name_count, self.net_object_count)
            + struct.pack("<ii", self.format.engine_version, self.format.cooker_version)
            + struct.pack("<I", int(compression_flags))
            + struct.pack("<i", len(chunks))
            + b"".join(chunk.serialize() for chunk in chunks)
            + struct.pack("<I", 0)  # Package source marker.
            + struct.pack("<i", 0)  # No additional packages to cook.
            + struct.pack("<i", 0)  # No texture allocations.
        )

    def serialize(self, *, compress: bool = False) -> bytes:
        """Serialize the package, optionally compressing its tables and payloads."""
        # All names and objects must already be registered.
        payloads = self.serialize_payloads()
        import_data = self.serialize_imports()
        dependency_data = self.serialize_dependencies()

        # This also registers all names in exports
        export_table_size = len(self.serialize_exports(payloads, data_offset=0))

        name_data = self.serialize_names()
        placeholder_layout = PackageLayout(0, 0, 0, 0, 0)

        table_size = len(name_data) + len(import_data) + export_table_size + len(dependency_data)
        payload_size = sum(len(payload) for payload in payloads)

        chunk_count = 0
        if compress:
            chunk_count = int(table_size > 0)
            chunk_count += (payload_size + COMPRESSION_CHUNK_SIZE - 1) // COMPRESSION_CHUNK_SIZE

        compression_flags = CompressionFlags.LZO if chunk_count else CompressionFlags.NONE
        placeholder_chunks = tuple(CompressedChunk(0, 0, 0, 0) for _ in range(chunk_count))

        logical_header_size = len(self.serialize_header(placeholder_layout))
        header_size = len(
            self.serialize_header(placeholder_layout, compression_flags=compression_flags, chunks=placeholder_chunks)
        )

        names_offset = logical_header_size
        imports_offset = names_offset + len(name_data)
        exports_offset = imports_offset + len(import_data)
        dependencies_offset = exports_offset + export_table_size
        payload_offset = dependencies_offset + len(dependency_data)

        layout = PackageLayout(names_offset, imports_offset, exports_offset, dependencies_offset, payload_offset)

        expected_sizes = tuple(len(payload) for payload in payloads)
        expected_counts = (len(self._imports), len(self._exports))
        payloads = self.serialize_payloads(layout.payload_offset)

        if tuple(len(payload) for payload in payloads) != expected_sizes:
            msg = "Payload sizes changed after package layout was finalized"
            raise RuntimeError(msg)

        if (len(self._imports), len(self._exports)) != expected_counts:
            msg = "Object tables changed after package layout was finalized"
            raise RuntimeError(msg)

        export_data = self.serialize_exports(payloads, data_offset=layout.payload_offset)
        body = name_data + import_data + export_data + dependency_data + b"".join(payloads)

        if not chunk_count:
            return self.serialize_header(layout) + body

        chunks: list[CompressedChunk] = []
        compressed_data: list[bytes] = []
        compressed_offset = header_size

        chunk_ranges: list[tuple[int, int]] = []
        if table_size:
            chunk_ranges.append((0, table_size))

        chunk_ranges.extend(
            (offset, min(offset + COMPRESSION_CHUNK_SIZE, len(body)))
            for offset in range(table_size, len(body), COMPRESSION_CHUNK_SIZE)
        )

        for start, end in chunk_ranges:
            data = body[start:end]
            compressed = compress_chunk(data, signature=PACKAGE_SIGNATURE)

            chunks.append(
                CompressedChunk(
                    uncompressed_offset=logical_header_size + start,
                    uncompressed_size=len(data),
                    compressed_offset=compressed_offset,
                    compressed_size=len(compressed),
                )
            )
            compressed_data.append(compressed)
            compressed_offset += len(compressed)

        header_data = self.serialize_header(layout, compression_flags=compression_flags, chunks=tuple(chunks))

        if len(chunks) != chunk_count or len(header_data) != header_size:
            msg = "Compression chunk table changed after package layout was finalized"
            raise RuntimeError(msg)

        return header_data + b"".join(compressed_data)

    def ensure_import(
        self, name: FName, outer: ReferencePath, class_package: FName, class_name: FName
    ) -> ReferencePath:
        """Register an import or reuse its existing definition."""
        obj = ExternalReference(name, class_package, class_name, outer)
        reference = obj.reference()

        try:
            existing = self.lookup_object_by_path(reference)
        except KeyError:
            return self.add_import(obj)

        if (
            not isinstance(existing, ExternalReference)
            or existing.class_package != obj.class_package
            or existing.class_name != obj.class_name
        ):
            msg = f"Conflicting import definition for {reference}"
            raise ValueError(msg)

        return reference

    def is_package_object(self, obj: UObject | ExternalReference) -> bool:
        """Check whether an object represents a package."""
        if isinstance(obj, ExternalReference):
            return ReferencePath(obj.class_package) + obj.class_name == CORE_PACKAGE_CLASS_PATH

        return obj.object_class == CORE_PACKAGE_CLASS_PATH

    def object_path(self, obj: UObject | ExternalReference) -> str:
        """Format an object's path using Unreal's separators."""
        if obj.outer.is_none():
            if isinstance(obj, UObject) and not self.is_package_object(obj):
                return f"{self.name}.{obj.name}"

            return str(obj.name)

        outer = self.lookup_object_by_path(obj.outer)
        separator = "."

        if not self.is_package_object(outer):
            if outer.outer.is_none():
                # A root export has the physical package as its implicit outer.
                if isinstance(outer, UObject):
                    separator = ":"
            else:
                grandparent = self.lookup_object_by_path(outer.outer)

                if self.is_package_object(grandparent):
                    separator = ":"

        return f"{self.object_path(outer)}{separator}{obj.name}"

    def format_object(self, obj: UObject | ExternalReference) -> str:
        """Format an object as ClassName'ObjectPath'."""
        if isinstance(obj, ExternalReference):
            class_name = obj.class_name
        elif obj.object_class.is_none():
            class_name = CLASS_CLASS_NAME
        else:
            class_object = self.lookup_object_by_path(obj.object_class)
            class_name = class_object.name

        return f"{class_name}'{self.object_path(obj)}'"

    def iter_exports(self) -> Iterator[UObject]:
        """Iterate over this package's exported objects."""
        yield from self._exports


def serialize_fstring(value: str | ReferencePath | Name) -> bytes:
    value = str(value)
    try:
        encoded = value.encode("ascii") + b"\0"
        length = len(encoded)
    except UnicodeEncodeError:
        encoded = value.encode("utf-16-le") + b"\0\0"
        length = -(len(encoded) // 2)

    return struct.pack("<i", length) + encoded


NONE_NAME = FName("None")
CORE_PACKAGE_NAME = FName("Core")

OBJECT_CLASS_NAME = FName("Object")
PACKAGE_CLASS_NAME = FName("Package")
CLASS_CLASS_NAME = FName("Class")
INTERFACE_CLASS_NAME = FName("Interface")
ENUM_CLASS_NAME = FName("Enum")
FUNCTION_CLASS_NAME = FName("Function")
STATE_CLASS_NAME = FName("State")
SCRIPT_STRUCT_CLASS_NAME = FName("ScriptStruct")
STRING_PROPERTY_CLASS_NAME = FName("StrProperty")
INT_ATTR_PROPERTY_CLASS_NAME = FName("IntAttributeProperty")
FLOAT_ATTR_PROPERTY_CLASS_NAME = FName("FloatAttributeProperty")
ATTRIBUTE_MODIFIER_CLASS_NAME = FName("AttributeModifier")
BYTE_ATTR_PROPERTY_CLASS_NAME = FName("ByteAttributeProperty")
COMPONENT_CLASS_NAME = FName("Component")
VECTOR_CLASS_NAME = FName("Vector")
ROTATOR_CLASS_NAME = FName("Rotator")
QUERY_INTERFACE_NAME = FName("QueryInterface")

CORE_PACKAGE_PATH = ReferencePath(CORE_PACKAGE_NAME)
CORE_OBJECT_PATH = CORE_PACKAGE_PATH + OBJECT_CLASS_NAME
CORE_PACKAGE_CLASS_PATH = CORE_PACKAGE_PATH + PACKAGE_CLASS_NAME
CORE_CLASS_PATH = CORE_PACKAGE_PATH + CLASS_CLASS_NAME
CORE_INTERFACE_PATH = CORE_PACKAGE_PATH + INTERFACE_CLASS_NAME
CORE_ENUM_PATH = CORE_PACKAGE_PATH + ENUM_CLASS_NAME
CORE_FUNCTION_PATH = CORE_PACKAGE_PATH + FUNCTION_CLASS_NAME
CORE_STATE_PATH = CORE_PACKAGE_PATH + STATE_CLASS_NAME
CORE_SCRIPT_STRUCT_PATH = CORE_PACKAGE_PATH + SCRIPT_STRUCT_CLASS_NAME
CORE_STRING_PROPERTY_CLASS_PATH = CORE_PACKAGE_PATH + STRING_PROPERTY_CLASS_NAME
CORE_INT_ATTRIBUTE_PROPERTY_CLASS_PATH = CORE_PACKAGE_PATH + INT_ATTR_PROPERTY_CLASS_NAME
CORE_FLOAT_ATTRIBUTE_PROPERTY_CLASS_PATH = CORE_PACKAGE_PATH + FLOAT_ATTR_PROPERTY_CLASS_NAME
CORE_ATTRIBUTE_MODIFIER_CLASS_PATH = CORE_PACKAGE_PATH + ATTRIBUTE_MODIFIER_CLASS_NAME
CORE_BYTE_ATTRIBUTE_PROPERTY_CLASS_PATH = CORE_PACKAGE_PATH + BYTE_ATTR_PROPERTY_CLASS_NAME
CORE_COMPONENT_PATH = CORE_PACKAGE_PATH + COMPONENT_CLASS_NAME
CORE_VECTOR_PATH = CORE_OBJECT_PATH + VECTOR_CLASS_NAME
CORE_ROTATOR_PATH = CORE_OBJECT_PATH + ROTATOR_CLASS_NAME
QUERY_INTERFACE_PATH = CORE_OBJECT_PATH + QUERY_INTERFACE_NAME

RETURN_VALUE_NAME = FName("ReturnValue")
DEFAULT_OBJECT_PREFIX = "Default__"
ATTRIBUTE_BASE_VALUE_SUFFIX = "BaseValue"
ATTRIBUTE_MODIFIER_STACK_SUFFIX = "ModifierStack"

ENGINE_ACTOR_PATH = ReferencePath("Engine.Actor")
