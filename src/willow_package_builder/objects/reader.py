from typing import TYPE_CHECKING, cast

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from willow_package_builder.logging import SourceLocation, error_context
from willow_package_builder.logging.diagnostics import ObjectDefinitionError
from willow_package_builder.upackage import FName, ReferencePath

from .definitions import (
    Definition,
    FolderDefinition,
    ObjectDefinition,
    ObjectDefinitionFlag,
    ObjectField,
)

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterator
    from pathlib import Path

    from yaml import SafeLoader as _SafeLoader
    from yaml.nodes import Node
else:
    try:
        from yaml import CSafeLoader as _SafeLoader
    except ImportError:
        from yaml import SafeLoader as _SafeLoader


class ObjectLoader(_SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, object]:
        mapping: dict[Hashable, object] = {}

        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)

            if not isinstance(key, str):
                msg = "Object definition mapping keys must be strings"
                raise ConstructorError(None, None, msg, key_node.start_mark)

            if key in mapping:
                msg = f"Duplicate YAML key {key!r}"
                raise ConstructorError(None, None, msg, key_node.start_mark)

            mapping[key] = self.construct_object(value_node, deep=deep)

        return mapping


def parse_object_flags(value: object) -> frozenset[ObjectDefinitionFlag]:
    """Parse the supported object flags."""
    if not isinstance(value, list):
        msg = f"Expected: list; received: {type(value).__name__}"
        raise ObjectDefinitionError(msg)

    flags: set[ObjectDefinitionFlag] = set()

    for index, item in enumerate(value):
        with error_context(index=index):
            if not isinstance(item, str) or item not in ObjectDefinitionFlag:
                supported = ", ".join(flag.value for flag in ObjectDefinitionFlag)
                msg = f"Unknown object flag {item!r}; Supported: {supported}"
                raise ObjectDefinitionError(msg)

            flags.add(ObjectDefinitionFlag(item))

    return frozenset(flags)


def _collect_source_locations(node: Node) -> dict[tuple[str | int, ...], SourceLocation]:
    """Index YAML fields and elements before constructing Python values."""
    locations: dict[tuple[str | int, ...], SourceLocation] = {}
    active: set[int] = set()

    def visit(
        current: Node, path: tuple[str | int, ...], location: SourceLocation | None = None
    ) -> None:
        locations[path] = location or SourceLocation(
            current.start_mark.line + 1, current.start_mark.column + 1
        )

        if id(current) in active:
            msg = "Recursive YAML aliases are not supported"
            raise ConstructorError(None, None, msg, current.start_mark)

        active.add(id(current))
        try:
            if isinstance(current, MappingNode):
                for key, value in current.value:
                    if not isinstance(key, ScalarNode):
                        continue
                    if key.tag != "tag:yaml.org,2002:str":
                        continue

                    key_location = SourceLocation(
                        key.start_mark.line + 1, key.start_mark.column + 1
                    )
                    visit(value, (*path, key.value.casefold()), key_location)

            elif isinstance(current, SequenceNode):
                for index, value in enumerate(current.value):
                    visit(value, (*path, index))
        finally:
            active.remove(id(current))

    visit(node, ())
    return locations


def _read_yaml_documents(
    source: Path,
) -> Iterator[tuple[object, SourceLocation, dict[tuple[str | int, ...], SourceLocation]]]:
    """Read YAML documents with their original starting locations."""
    with source.open(encoding="utf-8") as file:
        loader = ObjectLoader(file)
        try:
            while loader.check_data():
                node = loader.get_node()
                if node is None:
                    break

                location = SourceLocation(node.start_mark.line + 1, node.start_mark.column + 1)
                source_locations = _collect_source_locations(node)
                yield loader.construct_document(node), location, source_locations
        finally:
            loader.dispose()


def _get_object_name(source: Path, document: int, data: dict[str, object]) -> FName:
    with error_context(field="Name"):
        if document == 1:
            if ObjectField.NAME in data:
                msg = "First object must omit Name; it comes from the filename"
                raise ObjectDefinitionError(msg)

            name = source.stem
        else:
            name = data.pop(ObjectField.NAME, None)

        if not isinstance(name, str) or not name.strip() or "." in name or ":" in name:
            msg = "Name must be a nonempty local name containing neither '.' nor ':'"
            raise ObjectDefinitionError(msg)
        return FName(name)


def _get_object_class(data: dict[str, object]) -> ReferencePath:
    with error_context(field="Class"):
        class_name = data.pop(ObjectField.CLASS, None)
        if not isinstance(class_name, str) or not class_name.strip():
            msg = "Class must be a nonempty string"
            raise ObjectDefinitionError(msg)
        return ReferencePath(class_name)


def _get_object_outer_and_path(
    definitions: list[ObjectDefinition],
    registered: dict[ReferencePath, ObjectDefinition],
    data: dict[str, object],
    root: Definition | None,
    name: FName,
) -> tuple[Definition | None, ReferencePath]:
    with error_context(field="Outer"):
        if not definitions:
            if ObjectField.OUTER in data:
                msg = "First object cannot specify Outer"
                raise ObjectDefinitionError(msg)

            outer = root
            local_path = ReferencePath(name) if outer is None else outer.reference + name
        else:
            primary = definitions[0]
            outer = primary

            if (outer_name := data.pop(ObjectField.OUTER, None)) is not None:
                if (
                    not isinstance(outer_name, str)
                    or not outer_name.strip()
                    or ":" in outer_name
                    or any(not segment.strip() for segment in outer_name.split("."))
                ):
                    msg = "Outer must be a valid object path"
                    raise ObjectDefinitionError(msg)

                outer_path = (
                    primary.reference
                    if ReferencePath(outer_name) == ReferencePath(primary.name)
                    else ReferencePath(outer_name, primary.reference)
                )

                resolved = registered.get(outer_path)

                if resolved is None:
                    msg = f"Outer {outer_name!r} must refer to an earlier object in the same file"
                    raise ObjectDefinitionError(msg)

                outer = resolved

            # Construct a file-local path, independent of directory ownership.
            local_path = outer.reference + name

        return outer, local_path


def _get_object_archetype(data: dict[str, object]) -> str | None:
    with error_context(field="Archetype"):
        raw_archetype = data.pop(ObjectField.ARCHETYPE, None)
        if raw_archetype is None:
            return None

        if not isinstance(raw_archetype, str) or not raw_archetype.strip():
            msg = "Archetype must be a nonempty reference string"
            raise ObjectDefinitionError(msg)

        return raw_archetype.strip()


def _get_object_properties(data: dict[str, object]) -> dict[FName, object]:
    properties: dict[FName, object] = {}
    for raw_key, raw_value in data.items():
        with error_context(field=raw_key):
            key = FName(raw_key)
            if key in properties:
                msg = "Duplicate property"
                raise ObjectDefinitionError(msg)

            properties[key] = raw_value

    return properties


def _read_object_document(
    definitions: list[ObjectDefinition],
    registered: dict[ReferencePath, ObjectDefinition],
    source: Path,
    root: Definition | None,
    document: int,
    data: object,
    location: SourceLocation,
    source_locations: dict[tuple[str | int, ...], SourceLocation],
) -> tuple[ObjectDefinition, ReferencePath]:
    if not isinstance(data, dict):
        msg = "Expected an object mapping"
        raise ObjectDefinitionError(msg)

    data = cast("dict[str, object]", data)

    name = _get_object_name(source, document, data)

    class_name = _get_object_class(data)

    outer, local_path = _get_object_outer_and_path(definitions, registered, data, root, name)

    existing = registered.get(local_path)

    if existing is not None:
        with error_context(field="Name"):
            msg = f"Duplicate object {local_path}\nFirst declared in document {existing.document}"
            raise ObjectDefinitionError(msg)

    with error_context(field="Flags"):
        flags = parse_object_flags(data.pop(ObjectField.FLAGS, []))

    archetype = _get_object_archetype(data)

    properties = _get_object_properties(data)

    return ObjectDefinition(
        name,
        outer,
        source,
        class_name,
        properties,
        document,
        flags,
        archetype,
        yaml_root=definitions[0].reference if definitions else local_path,
        location=location,
        source_locations=source_locations,
    ), local_path


def read_object_file(source: Path, root: Definition | None) -> list[ObjectDefinition]:
    definitions: list[ObjectDefinition] = []
    registered: dict[ReferencePath, ObjectDefinition] = {}

    try:
        for document, (data, location, source_locations) in enumerate(
            _read_yaml_documents(source), start=1
        ):
            with error_context(source=source, location=location, source_locations=source_locations):
                definition, local_path = _read_object_document(
                    definitions,
                    registered,
                    source,
                    root,
                    document,
                    data,
                    location,
                    source_locations,
                )
                registered[local_path] = definition
                definitions.append(definition)

                if definition.outer is not None:
                    definition.outer.children.append(definition)

    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        location = SourceLocation(mark.line + 1, mark.column + 1) if mark is not None else None
        detail = error.problem or error.context or "Malformed YAML"
        msg = f"Invalid object YAML: {detail}"
        raise ObjectDefinitionError(msg, location=location, context=str(source)) from error
    except yaml.YAMLError as error:
        msg = f"Invalid object YAML: {error}"
        raise ObjectDefinitionError(msg, context=str(source)) from error

    if not definitions:
        msg = "Object file contains no documents"
        raise ObjectDefinitionError(msg, context=str(source))

    return definitions


def walk_objects_directory(directory: Path) -> list[Definition]:
    declarations: list[Definition] = []
    registered: dict[ReferencePath, Definition] = {}

    if not directory.is_dir():
        msg = "Objects directory does not exist or is not a directory"
        raise ObjectDefinitionError(msg, context=str(directory))

    def register(declaration: Definition) -> None:
        path = declaration.reference
        existing = registered.get(path)

        if existing is not None:
            location = declaration.location if isinstance(declaration, ObjectDefinition) else None
            previous_location = (
                existing.location if isinstance(existing, ObjectDefinition) else None
            )
            previous_source = str(existing.source)
            if previous_location is not None:
                previous_source = f"{previous_source}:{previous_location}"

            msg = f"Duplicate object path {path!r}\nFirst declared at {previous_source}"
            raise ObjectDefinitionError(msg, location=location, context=str(declaration.source))

        registered[path] = declaration
        declarations.append(declaration)

        if declaration.outer is not None:
            children = declaration.outer.children
            if declaration not in children:
                children.append(declaration)

    def visit(folder: Path, outer: Definition | None) -> None:
        entries = sorted(folder.iterdir(), key=lambda entry: (entry.name.casefold(), entry.name))

        # Register this directory's objects before examining subdirectories.
        for source in entries:
            if not source.is_file() or source.suffix.casefold() not in (".yaml", ".yml"):
                continue

            for declaration in read_object_file(source, outer):
                register(declaration)

        for child_directory in entries:
            if not child_directory.is_dir():
                continue

            name = child_directory.name

            if not name.strip() or "." in name or ":" in name:
                msg = "Folder name must be a nonempty local name containing neither '.' nor ':'"
                raise ObjectDefinitionError(msg, context=str(child_directory))

            name = FName(name)

            path = ReferencePath(name) if outer is None else outer.reference + name
            child_outer = registered.get(path)

            if child_outer is None:
                child_outer = FolderDefinition(name, outer, child_directory)
                register(child_outer)

            visit(child_directory, child_outer)

    visit(directory, None)
    return declarations
