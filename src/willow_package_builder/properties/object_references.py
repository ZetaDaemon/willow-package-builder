from typing import TYPE_CHECKING

from willow_package_builder.build_settings import get_build_settings
from willow_package_builder.compiler.semantics.intrinsics import IntrinsicDefinition
from willow_package_builder.logging import ObjectDefinitionError
from willow_package_builder.upackage import (
    CORE_CLASS_PATH,
    CORE_OBJECT_PATH,
    CORE_PACKAGE_CLASS_PATH,
    ExternalReference,
    Package,
    ReferencePath,
    UObject,
)

if TYPE_CHECKING:
    from pathlib import Path

    from willow_package_builder.builder.build_context import BuildContext
    from willow_package_builder.builder.object_database import ObjectRecord
    from willow_package_builder.properties.values import ObjectValue


def _import_required_object(
    package: Package, context: BuildContext, directory: Path, record: ObjectRecord
) -> ReferencePath:
    """Import an indexed export using the actual classes of its outers."""
    owner = next(config for config in context.packages if config.directory == directory)
    outer = ReferencePath()
    segments = record.path.full_split()

    for index, name in enumerate(segments):
        path = ReferencePath(list(segments[: index + 1]))
        entry = context.objects.lookup(directory, path)

        if entry is not None:
            expected_class = entry.class_path
        elif index == 0 and name == owner.name:
            # The physical UPK package is an implicit outer, not an export.
            expected_class = CORE_PACKAGE_CLASS_PATH
        else:
            msg = f"Object inventory for {owner.name} is missing outer {path}"
            raise ObjectDefinitionError(msg)

        try:
            existing = package.lookup_object_by_path(path)
        except KeyError:
            class_package, class_name = expected_class.split(require_outer=True)
            outer = package.ensure_import(name, outer, class_package.name, class_name)
        else:
            if isinstance(existing, ExternalReference):
                actual_class = ReferencePath(existing.class_package) + existing.class_name
            elif existing.object_class.is_none():
                actual_class = CORE_CLASS_PATH
            else:
                class_object = package.lookup_object_by_path(existing.object_class)
                actual_class = ReferencePath(package.object_path(class_object))

            if actual_class != expected_class:
                msg = (
                    f"Reference {path} has conflicting classes: "
                    f"{actual_class} locally and {expected_class} "
                    f"in required package {owner.name}"
                )
                raise ObjectDefinitionError(msg)

            outer = existing.reference()

    return outer


def import_external_object(
    value: ObjectValue, package: Package, context: BuildContext
) -> ReferencePath:
    """Import an external object, assuming unknown nested outers are Objects."""
    path = value.path
    segments = path.full_split()

    if len(segments) < 2 or any(not segment for segment in segments):  # noqa: PLR2004
        msg = f"External object reference requires a full path: {value.path}"
        raise ValueError(msg)

    package_name, *nested_names, object_name = segments

    package_reference = ReferencePath(package_name)

    try:
        existing_package = package.lookup_object_by_path(package_reference)
    except KeyError:
        existing_package = None

    config = next(config for config in context.packages if config.name == package.name)
    required = context.find_required_object(config.directory, path)

    if required is not None:
        directory, record = required
        return _import_required_object(package, context, directory, record)

    internal_package = isinstance(existing_package, UObject) or package_name == package.name

    if internal_package and not get_build_settings().allow_unknown_internal_references:
        msg = (
            f"Unknown object reference {value.path!r}; "
            f"package {package_name!r} is defined by the current UPK, "
            "and the object was not found in its required UPKs"
        )
        raise ObjectDefinitionError(msg)

    if isinstance(existing_package, UObject):
        outer = existing_package.reference()
    else:
        outer = package.ensure_import(
            package_name, ReferencePath(), *CORE_PACKAGE_CLASS_PATH.full_split()
        )

    for name in nested_names:
        reference = outer + name

        try:
            existing = package.lookup_object_by_path(reference)
        except KeyError:
            outer = package.ensure_import(name, outer, *CORE_OBJECT_PATH.full_split())
        else:
            # Preserve class information for already registered outers.
            outer = existing.reference()

    package_key = value.class_name.get_outer().name

    definition = context.references.lookup_class(value.class_name)

    if isinstance(definition, IntrinsicDefinition):
        class_package, class_name = definition.path.split(require_outer=True)
        class_package = class_package.name
    else:
        config = next(config for config in context.packages if config.name == package_key)
        class_package = config.name
        class_name = definition.name

    return package.ensure_import(object_name, outer, class_package, class_name)
