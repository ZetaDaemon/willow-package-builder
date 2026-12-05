from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast

from willow_package_builder.builder.struct_layout import requires_binary_struct
from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.parser.defaults_parser import (
    ArrayDefaultOperation,
    ArrayDefaultOperationCategory,
    ArrayDefaults,
)
from willow_package_builder.logging import (
    CompilationError,
    ValueBuildError,
    WarningCode,
    error_context,
    warn,
)
from willow_package_builder.package_config import collect_visible_packages
from willow_package_builder.properties.reference_text import parse_reference_text
from willow_package_builder.properties.values import (
    ArrayValue,
    BoolValue,
    ByteValue,
    DelegateValue,
    FloatValue,
    IdentifierValue,
    IntValue,
    NameValue,
    NullValue,
    ObjectValue,
    StringValue,
    StructValue,
    Value,
)
from willow_package_builder.upackage import (
    CORE_CLASS_PATH,
    INT32_MAX,
    UINT8_MAX,
    FName,
    ReferencePath,
)

from .build_component import BuildComponent

if TYPE_CHECKING:
    from collections.abc import Mapping

    from willow_package_builder.builder.classes.struct_builder import StructBuilder
    from willow_package_builder.compiler.syntax.declarations import VariableDeclaration

    from .classes.enum_builder import EnumBuilder


@dataclass
class ValueBuilder(BuildComponent):
    enums: EnumBuilder
    struct_builder: StructBuilder
    implicit_fixed_index: bool = field(default=False, kw_only=True)
    reference_base: ReferencePath | None = field(default=None, kw_only=True)
    yaml_root: ReferencePath | None = field(default=None, kw_only=True)
    external_archetype: ReferencePath | None = field(default=None, kw_only=True)
    known_archetype_properties: frozenset[FName] = field(default_factory=frozenset)
    reference_scope: Mapping[FName, ReferencePath] = field(default_factory=dict, kw_only=True)

    def _build_object_value(
        self, value: object, resolved_type: ResolvedType
    ) -> ObjectValue | NullValue:
        if value is None:
            return NullValue()

        if isinstance(value, ReferencePath):
            if value.is_none():
                return NullValue()

            annotation = None
            path = value
        elif isinstance(value, str) and value.strip():
            annotation, path = parse_reference_text(
                value, reference_base=self.reference_base, yaml_root=self.yaml_root
            )
        else:
            msg = f"Expected an object reference or null, got {value!r}"
            raise ValueBuildError(msg)

        if path.outer is None:
            path = self.reference_scope.get(path.name, path)

        class_path = resolved_type.declaration_path

        if class_path is None:
            msg = "Object property has no declared class"
            raise ValueError(msg)

        annotation = self.resolve_reference_annotation(annotation, class_path)
        return ObjectValue(annotation, path)

    def _build_class_value(self, value: object) -> ObjectValue | NullValue:
        if value is None:
            return NullValue()

        if isinstance(value, ReferencePath):
            if value.is_none():
                return NullValue()

            annotation = None
            path = value
        elif isinstance(value, str) and value.strip():
            annotation, path = parse_reference_text(value)
        else:
            msg = f"Expected a class reference or null, got {value!r}"
            raise ValueBuildError(msg)

        annotation = self.resolve_reference_annotation(annotation, CORE_CLASS_PATH)
        visible = collect_visible_packages(self.config, self.context.packages)

        try:
            path = self.context.references.resolve_class_path(
                path, self.config.name, visible, include_intrinsics=True
            )
        except CompilationError as error:
            msg = error.args[0]
            raise ValueBuildError(
                msg, location=error.location, context=error.context, frames=error.frames
            ) from error

        return ObjectValue(annotation, path)

    def _build_array_value(self, value: object, resolved_type: ResolvedType) -> ArrayValue:
        match value:
            case ():
                return ArrayValue()

            case None if self.config.name in self.context.references.reference_packages:
                return ArrayValue()

            case list():
                element_type = resolved_type.arguments[0]
                elements = cast("list[object]", value)
                values = replace(self, external_archetype=None)

                result = ArrayValue()
                for index, element in enumerate(elements):
                    with error_context(index=index):
                        result.elements.append(values.build_value(element, element_type))
                return result

            case _:
                msg = f"Expected an array, got {value!r}"
                raise ValueBuildError(msg)

    def _build_struct_value(
        self, value: object, resolved_type: ResolvedType, existing: Value | None = None
    ) -> StructValue:
        match value:
            case ():
                value = {}
            case _:
                pass
        if not isinstance(value, dict):
            msg = f"Expected a struct mapping, got {value!r}"
            raise ValueBuildError(msg)

        path = resolved_type.declaration_path

        if path is None:
            msg = "Struct type has no declaration path"
            raise ValueError(msg)

        if existing is not None and not isinstance(existing, StructValue):
            msg = "Existing property value is not a struct"
            raise ValueError(msg)

        # Establish the baseline for partially supplied nested fields.
        base = self.struct_builder.make_struct(path, existing=existing)

        fields: dict[FName, object] = {}

        for raw_name, raw_value in value.items():
            if isinstance(raw_name, FName):
                name = raw_name
            elif isinstance(raw_name, str):
                name = FName(raw_name)
            else:
                msg = "Struct field names must be names or strings"
                raise ValueBuildError(msg)

            if name in fields:
                msg = f"Duplicate struct field {name}"
                raise ValueBuildError(msg)

            fields[name] = raw_value

        supplied = self.build_struct_values(path, fields, base.values)

        if isinstance(existing, StructValue):
            self._warn_external_binary_defaults(path, supplied)

        try:
            return self.struct_builder.make_struct(path, supplied, base)
        except ValueError as error:
            msg = str(error)
            raise ValueBuildError(msg) from error

    def build_value(
        self, value: object, resolved_type: ResolvedType, existing: Value | None = None
    ) -> Value:
        """Convert Python data into a value of its declared type."""
        match resolved_type.category, value:
            case TypeCategory.INT, int() if not isinstance(value, bool):
                if -(INT32_MAX + 1) <= value <= INT32_MAX:
                    return IntValue(value)

            case TypeCategory.BYTE, int() if not isinstance(value, bool):
                if 0 <= value <= UINT8_MAX:
                    return ByteValue(value)

            case TypeCategory.FLOAT, (int() | float()) if not isinstance(value, bool):
                return FloatValue(float(value))

            case TypeCategory.BOOL, bool():
                return BoolValue(value)

            case TypeCategory.STRING, str():
                return StringValue(value)

            case TypeCategory.NAME, None:
                return NameValue()

            case TypeCategory.NAME, FName():
                return NameValue(value)

            case TypeCategory.NAME, str():
                return NameValue(FName(value))

            case TypeCategory.ENUM, (str() | FName()):
                try:
                    return self.enums.construct_value(
                        IdentifierValue(ReferencePath(value)), resolved_type
                    )
                except ValueError as error:
                    msg = str(error)
                    raise ValueBuildError(msg) from error

            case TypeCategory.INTERFACE, None:
                return NullValue()

            case TypeCategory.OBJECT, _:
                return self._build_object_value(value, resolved_type)

            case TypeCategory.CLASS, _:
                return self._build_class_value(value)

            case TypeCategory.ARRAY, _:
                return self._build_array_value(value, resolved_type)

            case TypeCategory.STRUCT, _:
                return self._build_struct_value(value, resolved_type, existing)

            case TypeCategory.DELEGATE, None:
                return DelegateValue()

            case TypeCategory.DELEGATE, _:
                msg = "Non-empty delegate values are not implemented"
                raise NotImplementedError(msg)

            case (
                TypeCategory.INT
                | TypeCategory.BYTE
                | TypeCategory.FLOAT
                | TypeCategory.BOOL
                | TypeCategory.STRING
                | TypeCategory.NAME
                | TypeCategory.ENUM,
                _,
            ):
                pass

            case _:
                msg = f"Building values of type {resolved_type.category.value} is not implemented"
                raise NotImplementedError(msg)

        msg = f"Invalid {resolved_type.category.value} value: {value!r}"
        raise ValueBuildError(msg)

    def build_field_value(
        self,
        definition: VariableDeclaration,
        value: object,
        resolved_type: ResolvedType,
        existing: Value | None = None,
    ) -> Value:
        if isinstance(value, ArrayDefaults):
            return self._build_indexed_array_value(definition, value, resolved_type, existing)

        if definition.array_dimension == 1:
            return self.build_value(value, resolved_type, existing)

        if self.implicit_fixed_index and not isinstance(value, list):
            indexed = ArrayDefaults(
                updates=[
                    ArrayDefaultOperation(
                        ArrayDefaultOperationCategory.SET_INDEX, values=(value,), index=0
                    )
                ]
            )
            return self._build_indexed_array_value(definition, indexed, resolved_type, existing)

        if not isinstance(value, list):
            msg = "Expected a fixed-size array"
            raise ValueBuildError(msg)

        if len(value) != definition.array_dimension:
            msg = f"Expected {definition.array_dimension} elements, got {len(value)}"
            raise ValueBuildError(msg)

        previous: list[Value] | None = None

        if existing is not None:
            if not isinstance(existing, ArrayValue):
                msg = "Existing fixed-array value is not an ArrayValue"
                raise ValueError(msg)

            if len(existing.elements) != definition.array_dimension:
                msg = "Existing fixed-array length does not match its declaration"
                raise ValueError(msg)

            previous = existing.elements

        result = ArrayValue()
        for index, element in enumerate(value):
            with error_context(index=index):
                result.elements.append(
                    self.build_value(
                        element, resolved_type, None if previous is None else previous[index]
                    )
                )
        return result

    def resolve_field_type(
        self, definition: VariableDeclaration, owner_class: ReferencePath
    ) -> ResolvedType:
        if owner_class.outer is None:
            msg = f"Expected fully qualified class, got {owner_class}"
            raise ValueError(msg)
        package_name = owner_class.outer.name
        config = next(config for config in self.context.packages if config.name == package_name)
        visible = collect_visible_packages(config, self.context.packages)

        with error_context(
            source=self.context.loader.source_path(owner_class), location=definition.location
        ):
            return self.context.references.resolve_type(
                definition.type_ref, owner_class, visible, self.context.parents
            )

    def build_class_values(
        self,
        class_path: ReferencePath,
        properties: dict[FName, object],
        defaults: dict[FName, Value] | None = None,
    ) -> dict[FName, Value]:
        """Convert supplied class properties into typed values."""
        result: dict[FName, Value] = {}

        for supplied_name, raw_value in properties.items():
            with error_context(field=str(supplied_name)):
                try:
                    member = self.context.references.resolve_variable(
                        class_path, supplied_name, self.context.parents
                    )
                    definition = member.declaration
                    resolved = self.resolve_field_type(definition, member.owner_class)
                except CompilationError as error:
                    msg = error.args[0]
                    raise ValueBuildError(
                        msg, location=error.location, context=error.context, frames=error.frames
                    ) from error

                name = definition.name

                if name in result:
                    msg = "Duplicate property"
                    raise ValueBuildError(msg)

                existing = None if defaults is None else defaults.get(name)
                values = self

                if name in self.known_archetype_properties:
                    values = replace(self, external_archetype=None)

                result[name] = values.build_field_value(definition, raw_value, resolved, existing)

        return result

    def build_struct_values(
        self,
        struct_path: ReferencePath,
        properties: dict[FName, object],
        defaults: dict[FName, Value] | None = None,
    ) -> dict[FName, Value]:
        """Convert supplied struct fields into typed values."""
        if struct_path.outer is None or struct_path.outer.outer is None:
            msg = f"Expected fully qualified struct, got {struct_path}"
            raise ValueError(msg)

        package_name = struct_path.base
        config = next(config for config in self.context.packages if config.name == package_name)
        visible = collect_visible_packages(config, self.context.packages)
        result: dict[FName, Value] = {}

        for supplied_name, raw_value in properties.items():
            with error_context(field=str(supplied_name)):
                try:
                    member = self.context.references.resolve_struct_variable(
                        struct_path, supplied_name, self.context.parents, visible
                    )
                    definition = member.declaration
                    resolved = self.resolve_field_type(definition, member.owner_class)
                except CompilationError as error:
                    msg = error.args[0]
                    raise ValueBuildError(
                        msg, location=error.location, context=error.context, frames=error.frames
                    ) from error

                name = definition.name

                if name in result:
                    msg = "Duplicate struct field"
                    raise ValueBuildError(msg)

                existing = None if defaults is None else defaults.get(name)
                result[name] = self.build_field_value(definition, raw_value, resolved, existing)

        return result

    def resolve_reference_annotation(
        self, annotation: ReferencePath | None, expected_class: ReferencePath
    ) -> ReferencePath:
        if annotation is None:
            return expected_class

        visible = collect_visible_packages(self.config, self.context.packages)

        try:
            path = self.context.references.resolve_class_path(
                annotation, self.config.name, visible, include_intrinsics=True
            )
        except CompilationError as error:
            msg = error.args[0]
            raise ValueBuildError(
                msg, location=error.location, context=error.context, frames=error.frames
            ) from error

        if not self.context.references.is_subclass(path, expected_class, self.context.parents):
            msg = f"Reference annotation {path} does not extend {expected_class}"
            raise ValueBuildError(msg)

        return path

    def _apply_array_default_operation(
        self,
        array: ArrayValue,
        update: ArrayDefaultOperation,
        element_type: ResolvedType,
        *,
        fixed: bool,
    ) -> None:
        category = update.category
        elements = array.elements

        if fixed and category is not ArrayDefaultOperationCategory.SET_INDEX:
            msg = f"{category.name} requires a dynamic array"
            raise ValueBuildError(msg)

        match category:
            case ArrayDefaultOperationCategory.SET_INDEX:
                index = update.index
                if index is None or index < 0 or (fixed and index >= len(elements)):
                    msg = f"Array index {index} out of bounds"
                    raise ValueBuildError(msg)

                (raw_value,) = update.values
                while len(elements) <= index:
                    elements.append(self.struct_builder.initial_value(element_type))

                elements[index] = self.build_value(raw_value, element_type, elements[index])

            case ArrayDefaultOperationCategory.ADD:
                (raw_value,) = update.values
                with error_context(index=len(elements)):
                    elements.append(self.build_value(raw_value, element_type))

            case ArrayDefaultOperationCategory.REMOVE_INDEX:
                index = update.index
                if index is None or not 0 <= index < len(elements):
                    msg = f"Array index {index} out of bounds"
                    raise ValueBuildError(msg)

                del elements[index]

            case ArrayDefaultOperationCategory.REMOVE:
                (raw_value,) = update.values
                search = self.build_value(raw_value, element_type)
                elements[:] = [
                    element
                    for element in elements
                    if not self._array_default_values_match(element, search)
                ]

            case ArrayDefaultOperationCategory.REPLACE:
                raw_search, raw_replacement = update.values
                search = self.build_value(raw_search, element_type)
                replacement = self.build_value(raw_replacement, element_type)
                for index, element in enumerate(elements):
                    if self._array_default_values_match(element, search):
                        elements[index] = deepcopy(replacement)

            case ArrayDefaultOperationCategory.EMPTY:
                elements.clear()

    @staticmethod
    def _array_default_values_match(left: Value, right: Value) -> bool:
        if isinstance(left, ObjectValue) and isinstance(right, ObjectValue):
            return left.path == right.path

        return left == right

    def _build_indexed_array_value(
        self,
        definition: VariableDeclaration,
        value: ArrayDefaults,
        resolved_type: ResolvedType,
        existing: Value | None,
    ) -> ArrayValue:
        fixed = definition.array_dimension > 1

        if not fixed and resolved_type.category is not TypeCategory.ARRAY:
            msg = "Indexed defaults require an array property"
            raise ValueBuildError(msg)

        element_type = resolved_type if fixed else resolved_type.arguments[0]

        if value.has_initial:
            initial = self.build_field_value(definition, value.initial, resolved_type, existing)
            if not isinstance(initial, ArrayValue):
                msg = "Array initializer did not produce an array"
                raise ValueError(msg)
            result = initial
        elif existing is not None:
            if not isinstance(existing, ArrayValue):
                msg = "Existing array value is not an ArrayValue"
                raise ValueError(msg)
            result = deepcopy(existing)
        elif fixed:
            result = ArrayValue(
                [
                    self.struct_builder.initial_value(element_type)
                    for _ in range(definition.array_dimension)
                ]
            )
        else:
            result = ArrayValue()

        if fixed and len(result.elements) != definition.array_dimension:
            msg = "Existing fixed-array length does not match its declaration"
            raise ValueError(msg)

        for update in value.updates:
            location_context = (
                error_context(location=update.location)
                if update.location is not None
                else nullcontext()
            )
            index_context = (
                error_context(index=update.index) if update.index is not None else nullcontext()
            )

            with location_context, index_context:
                self._apply_array_default_operation(result, update, element_type, fixed=fixed)

        return result

    def _warn_external_binary_defaults(
        self, struct_path: ReferencePath, supplied: dict[FName, Value]
    ) -> None:
        """Warn about unavailable defaults needed by serialized binary structs."""
        if self.external_archetype is None:
            return

        hierarchy = self.struct_builder.struct_hierarchy(struct_path)
        binary = any(
            requires_binary_struct(declaration, self.package.flags) for _, declaration in hierarchy
        )
        fields = {
            variable.name: (owner, variable)
            for owner, declaration in hierarchy
            for variable in declaration.variables
        }
        missing = fields.keys() - supplied.keys()

        if binary:
            if missing:
                omitted = ", ".join(sorted(str(name) for name in missing))
                msg = (
                    f"Values from external archetype {self.external_archetype} "
                    "are unavailable\n"
                    "Omitted binary struct fields use available class/struct defaults\n"
                    f"Fields: {omitted}"
                )
                warn(WarningCode.EXTERNAL_ARCHETYPE_DEFAULTS, msg)

            return

        # Supplied nested structs are checked during their own construction.
        # Check omitted nested structs that will be serialized from the baseline.
        for name, (owner, definition) in fields.items():
            if name not in missing:
                continue

            resolved = self.resolve_field_type(definition, owner)

            if resolved.category is not TypeCategory.STRUCT:
                continue

            nested_path = resolved.declaration_path

            if nested_path is None:
                msg = f"Struct field {name} has no declaration path"
                raise ValueError(msg)

            with error_context(field=str(name)):
                self._warn_external_binary_defaults(nested_path, {})
