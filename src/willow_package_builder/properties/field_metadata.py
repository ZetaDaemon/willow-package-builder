from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from willow_package_builder.package_config import collect_visible_packages

if TYPE_CHECKING:
    from willow_package_builder.builder.build_context import BuildContext
    from willow_package_builder.compiler.semantics.types import ResolvedType
    from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
    from willow_package_builder.upackage import FName, ReferencePath


@dataclass(frozen=True)
class FieldMetadata:
    """A field declaration and its resolved element type."""

    definition: VariableDeclaration
    resolved_type: ResolvedType


@dataclass
class FieldMetadataResolver:
    """Reuse resolved object and struct fields within the current build."""

    context: BuildContext

    _class_fields: dict[tuple[ReferencePath, FName], FieldMetadata] = field(
        default_factory=dict, init=False, repr=False
    )
    _struct_fields: dict[tuple[ReferencePath, FName], FieldMetadata] = field(
        default_factory=dict, init=False, repr=False
    )

    def resolve_class_field(self, class_path: ReferencePath, name: FName) -> FieldMetadata:
        """Resolve an object property, including inherited and delegate fields."""
        key = (class_path, name)
        cached = self._class_fields.get(key)
        if cached is not None:
            return cached

        member = self.context.references.resolve_variable(class_path, name, self.context.parents)
        metadata = self._resolve_metadata(member.declaration, member.owner_class)
        self._class_fields[key] = metadata
        return metadata

    def resolve_struct_field(self, struct_path: ReferencePath, name: FName) -> FieldMetadata:
        """Resolve a struct field, including fields inherited from parent structs."""
        key = (struct_path, name)
        cached = self._struct_fields.get(key)
        if cached is not None:
            return cached

        visible = self._visible_packages(struct_path.get_outer())
        member = self.context.references.resolve_struct_variable(struct_path, name, self.context.parents, visible)
        metadata = self._resolve_metadata(member.declaration, member.owner_class)
        self._struct_fields[key] = metadata
        return metadata

    def _visible_packages(self, owner_class: ReferencePath) -> set[FName]:
        """Find packages visible from the declaration's owning class."""
        package_name = owner_class.get_outer().name
        config = next(config for config in self.context.packages if config.name == package_name)
        return collect_visible_packages(config, self.context.packages)

    def _resolve_metadata(self, definition: VariableDeclaration, owner_class: ReferencePath) -> FieldMetadata:
        """Resolve a field's type in its declaring class's package scope."""
        resolved = self.context.references.resolve_type(
            definition.type_ref, owner_class, self._visible_packages(owner_class), self.context.parents
        )
        return FieldMetadata(definition, resolved)

    def clear(self) -> None:
        """Discard resolved fields when the declaration environment changes."""
        self._class_fields.clear()
        self._struct_fields.clear()
