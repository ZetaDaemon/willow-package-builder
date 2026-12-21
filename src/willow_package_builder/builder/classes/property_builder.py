from dataclasses import dataclass
from typing import TYPE_CHECKING

from willow_package_builder.builder.build_component import BuildComponent
from willow_package_builder.compiler.semantics.delegates import is_delegate_storage
from willow_package_builder.compiler.semantics.intrinsics import (
    ATTRIBUTE_PROPERTY_CLASS_PATHS,
)
from willow_package_builder.compiler.semantics.reference_database import ARRAY_TYPE
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.declarations import (
    TypeReference,
    VariableDeclaration,
)
from willow_package_builder.compiler.syntax.lexer import TokenCategory
from willow_package_builder.compiler.syntax.modifiers import VariableModifier
from willow_package_builder.logging import CompilationError
from willow_package_builder.package_config import collect_visible_packages
from willow_package_builder.payloads.class_payload import UClassPayload
from willow_package_builder.payloads.property_payloads import (
    PropertyFlags,
    UArrayPropertyPayload,
    UBoolPropertyPayload,
    UByteAttributePropertyPayload,
    UBytePropertyPayload,
    UClassPropertyPayload,
    UDelegatePropertyPayload,
    UFloatPropertyPayload,
    UInterfacePropertyPayload,
    UIntPropertyPayload,
    UNamePropertyPayload,
    UNumericAttributePropertyPayload,
    UObjectPropertyPayload,
    UPropertyPayload,
    UStrPropertyPayload,
    UStructPropertyPayload,
)
from willow_package_builder.upackage import (
    ATTRIBUTE_BASE_VALUE_SUFFIX,
    ATTRIBUTE_MODIFIER_STACK_SUFFIX,
    CORE_ATTRIBUTE_MODIFIER_CLASS_PATH,
    CORE_CLASS_PATH,
    NONE_NAME,
    FName,
    ObjectFlags,
    ReferencePath,
    UObject,
)

if TYPE_CHECKING:
    from willow_package_builder.builder.references import PackageReferences


ATTRIBUTE_MODIFIER_STACK_TYPE = TypeReference(
    ARRAY_TYPE, (TypeReference(CORE_ATTRIBUTE_MODIFIER_CLASS_PATH),)
)

VARIABLE_MODIFIER_FLAGS: dict[VariableModifier, PropertyFlags] = {
    VariableModifier.CONST: PropertyFlags.CONST,
    VariableModifier.EDIT_CONST: PropertyFlags.EDIT_CONST,
    VariableModifier.INIT: PropertyFlags.ALWAYS_INIT,
    VariableModifier.NO_EXPORT: PropertyFlags.NO_EXPORT,
    VariableModifier.DUPLICATE_TRANSIENT: PropertyFlags.DUPLICATE_TRANSIENT,
    VariableModifier.TRANSIENT: PropertyFlags.TRANSIENT,
    VariableModifier.PRIVATE_WRITE: PropertyFlags.PRIVATE_WRITE,
    VariableModifier.PROTECTED_WRITE: PropertyFlags.PROTECTED_WRITE,
    VariableModifier.PUBLIC: PropertyFlags.NONE,
    VariableModifier.PRIVATE: PropertyFlags.NONE,
    VariableModifier.PROTECTED: PropertyFlags.NONE,
    VariableModifier.INTERP: PropertyFlags.INTERP | PropertyFlags.EDIT,
    VariableModifier.EDIT_INLINE: PropertyFlags.EDIT_INLINE,
    VariableModifier.SERIALIZE_TEXT: PropertyFlags.SERIALIZE_TEXT,
    VariableModifier.NO_CLEAR: PropertyFlags.NO_CLEAR,
    VariableModifier.EXPORT: PropertyFlags.EXPORT_OBJECT,
    VariableModifier.INSTANCED: (
        PropertyFlags.EDIT_INLINE | PropertyFlags.EXPORT_OBJECT
    ),
    VariableModifier.INPUT: PropertyFlags.INPUT,
    VariableModifier.EDIT_FIXED_SIZE: PropertyFlags.EDIT_FIXED_SIZE,
    VariableModifier.NO_IMPORT: PropertyFlags.NO_IMPORT,
    VariableModifier.DATA_BINDING: PropertyFlags.DATA_BINDING,
    VariableModifier.NON_TRANSACTIONAL: PropertyFlags.NON_TRANSACTIONAL,
    VariableModifier.EDIT_HIDE: PropertyFlags.EDIT_HIDE,
    VariableModifier.EDIT_TEXT_BOX: PropertyFlags.EDIT_TEXT_BOX,
    VariableModifier.CONFIG: PropertyFlags.CONFIG,
    VariableModifier.GLOBAL_CONFIG: PropertyFlags.CONFIG | PropertyFlags.GLOBAL_CONFIG,
    VariableModifier.LOCALIZED: PropertyFlags.LOCALIZED,
    VariableModifier.ATTRIBUTE: PropertyFlags.ATTRIBUTE_VALUE | PropertyFlags.TRANSIENT,
    VariableModifier.ATTRIBUTE_MODIFIABLE: PropertyFlags.ATTRIBUTE_MODIFIABLE,
    VariableModifier.DEPRECATED: PropertyFlags.DEPRECATED,
    VariableModifier.EDITOR_ONLY: PropertyFlags.EDITOR_ONLY,
}

SUPPORTED_VARIABLE_MODIFIERS = frozenset(VARIABLE_MODIFIER_FLAGS)

ARRAY_INNER_FLAGS = (
    PropertyFlags.EXPORT_OBJECT
    | PropertyFlags.ALWAYS_INIT
    | PropertyFlags.EDIT_CONST
    | PropertyFlags.EDIT_INLINE
    | PropertyFlags.EDITOR_ONLY
    | PropertyFlags.CROSS_LEVEL
)


def variable_modifier_flags(
    modifiers: tuple[VariableModifier, ...], path: ReferencePath
) -> PropertyFlags:
    incompatible_pairs = (
        (VariableModifier.PRIVATE, VariableModifier.PROTECTED),
        (VariableModifier.PRIVATE, VariableModifier.PRIVATE_WRITE),
        (VariableModifier.PROTECTED, VariableModifier.PRIVATE_WRITE),
        (VariableModifier.PROTECTED, VariableModifier.PROTECTED_WRITE),
        (VariableModifier.PRIVATE_WRITE, VariableModifier.PROTECTED_WRITE),
    )

    flags = PropertyFlags.NONE

    for first, second in incompatible_pairs:
        if first in modifiers and second in modifiers:
            msg = f"Property {path} cannot combine {first.value!r} and {second.value!r}"
            raise CompilationError(msg)

    for modifier in modifiers:
        if modifier is VariableModifier.NATIVE:
            msg = f"Cannot compile native property {path}"
            raise CompilationError(msg)

        if modifier not in SUPPORTED_VARIABLE_MODIFIERS:
            msg = f"Variable modifier {modifier.value!r} is not implemented"
            raise NotImplementedError(msg)

        flags |= VARIABLE_MODIFIER_FLAGS[modifier]

    return flags


@dataclass
class PropertyBuilder(BuildComponent):
    references: PackageReferences

    def struct_needs_ctor_link(self, struct_path: ReferencePath) -> bool:
        """Check whether any inherited struct field requires construction."""
        hierarchy = self.context.references.struct_hierarchy(
            struct_path, self.context.parents, self.context.packages
        )

        for owner, declaration in hierarchy:
            package_name = owner.get_outer().name
            config = next(
                config
                for config in self.context.packages
                if config.name == package_name
            )
            visible = collect_visible_packages(config, self.context.packages)

            for variable in declaration.variables:
                if self.type_has_instanced_objects(
                    variable.type_ref, owner, variable.modifiers
                ):
                    return True

                resolved = self.context.references.resolve_type(
                    variable.type_ref, owner, visible, self.context.parents
                )

                match resolved.category:
                    case TypeCategory.STRING | TypeCategory.ARRAY:
                        return True

                    case TypeCategory.STRUCT:
                        path = resolved.declaration_path

                        if path is None:
                            msg = "Resolved struct has no declaration path"
                            raise ValueError(msg)

                        if self.struct_needs_ctor_link(path):
                            return True

                    case _:
                        pass

        return False

    def create_property(
        self,
        owner: UObject,
        declaration: VariableDeclaration,
        class_path: ReferencePath,
        flags: PropertyFlags = PropertyFlags.NONE,
    ) -> UObject:
        name = declaration.name
        path = owner.reference() + name
        type_ref = declaration.type_ref
        array_dimension = declaration.array_dimension

        if VariableModifier.ATTRIBUTE_MODIFIABLE in type_ref.modifiers:
            msg = f"attributemodifiable must be on a class field: {path}"
            raise CompilationError(msg)

        if VariableModifier.ATTRIBUTE_MODIFIABLE in declaration.modifiers:
            if not isinstance(owner.payload, UClassPayload):
                msg = f"attributemodifiable must be on a class field: {path}"
                raise CompilationError(msg)

            if VariableModifier.ATTRIBUTE in declaration.modifiers:
                msg = f"Specify either attribute or attributemodifiable on {path}"
                raise CompilationError(msg)

        if VariableModifier.ATTRIBUTE in type_ref.modifiers:
            msg = f"Attribute modifier must be on a class field: {path}"
            raise CompilationError(msg)

        attribute_property = (
            VariableModifier.ATTRIBUTE in declaration.modifiers
            or bool(flags & PropertyFlags.ATTRIBUTE_BASE_VALUE)
        )
        flags |= variable_modifier_flags(declaration.modifiers, path)
        flags |= variable_modifier_flags(type_ref.modifiers, path)
        resolved = self.context.references.resolve_type(
            type_ref,
            class_path,
            collect_visible_packages(self.config, self.context.packages),
            self.context.parents,
        )

        if VariableModifier.ATTRIBUTE_MODIFIABLE in declaration.modifiers and (
            resolved.category is not TypeCategory.FLOAT or array_dimension != 1
        ):
            msg = f"attributemodifiable currently requires a scalar float: {path}"
            raise CompilationError(msg)

        payload: UPropertyPayload

        match resolved.category:
            case TypeCategory.INT:
                payload = UIntPropertyPayload()

            case TypeCategory.OBJECT:
                if resolved.declaration_path is None:
                    msg = "Resolved object type has no declaration path"
                    raise ValueError(msg)

                payload = UObjectPropertyPayload(
                    property_class=self.references.class_object_reference(
                        resolved.declaration_path
                    )
                )

            case TypeCategory.INTERFACE:
                if resolved.declaration_path is None:
                    msg = "Resolved interface type has no declaration path"
                    raise ValueError(msg)

                payload = UInterfacePropertyPayload(
                    interface_class=self.references.class_object_reference(
                        resolved.declaration_path
                    )
                )

            case TypeCategory.BYTE:
                payload = UBytePropertyPayload()

            case TypeCategory.FLOAT:
                payload = UFloatPropertyPayload()

            case TypeCategory.BOOL:
                payload = UBoolPropertyPayload()

            case TypeCategory.NAME:
                payload = UNamePropertyPayload()

            case TypeCategory.STRING:
                payload = UStrPropertyPayload()
                flags |= PropertyFlags.NEED_CTOR_LINK

            case TypeCategory.CLASS:
                bound = resolved.arguments[0]

                if bound.declaration_path is None:
                    msg = "Resolved class bound has no declaration path"
                    raise ValueError(msg)

                payload = UClassPropertyPayload(
                    property_class=self.references.class_object_reference(
                        CORE_CLASS_PATH
                    ),
                    meta_class=self.references.class_object_reference(
                        bound.declaration_path
                    ),
                )

            case TypeCategory.ARRAY:
                payload = UArrayPropertyPayload(inner=ReferencePath())
                flags |= PropertyFlags.NEED_CTOR_LINK

            case TypeCategory.ENUM:
                if resolved.declaration_path is None:
                    msg = "Resolved enum type has no declaration path"
                    raise ValueError(msg)

                payload = UBytePropertyPayload(
                    enum=self.references.enum_reference(resolved.declaration_path)
                )

            case TypeCategory.STRUCT:
                if resolved.declaration_path is None:
                    msg = "Resolved struct type has no declaration path"
                    raise ValueError(msg)

                payload = UStructPropertyPayload(
                    struct=self.references.struct_reference(resolved.declaration_path)
                )

                if self.struct_needs_ctor_link(resolved.declaration_path):
                    flags |= PropertyFlags.NEED_CTOR_LINK

            case TypeCategory.DELEGATE:
                signature = resolved.declaration_path
                if signature is None:
                    msg = "Resolved delegate type has no signature path"
                    raise ValueError(msg)

                function = self.references.function_reference(signature)
                declared_storage = isinstance(
                    owner.payload, UClassPayload
                ) and is_delegate_storage(name, class_path, signature)

                payload = UDelegatePropertyPayload(
                    function=function,
                    source_delegate=(ReferencePath() if declared_storage else function),
                )

            case _:
                msg = f"Property {owner.reference()}.{name} requires unsupported type {resolved}"
                raise NotImplementedError(msg)

        instancing_flags = PropertyFlags.EDIT_INLINE | PropertyFlags.EXPORT_OBJECT

        if (
            isinstance(payload, UObjectPropertyPayload)
            and flags & instancing_flags == instancing_flags
        ):
            flags |= PropertyFlags.NEED_CTOR_LINK

        if attribute_property:
            property_class_path = ATTRIBUTE_PROPERTY_CLASS_PATHS.get(resolved.category)
            if property_class_path is None or array_dimension != 1:
                msg = f"Attribute property {path} currently requires a scalar byte, int, or float"
                raise NotImplementedError(msg)

            payload = (
                UByteAttributePropertyPayload()
                if resolved.category is TypeCategory.BYTE
                else UNumericAttributePropertyPayload()
            )
        else:
            property_class_path = self.context.references.property_class(resolved).path

        payload.array_dimension = array_dimension
        payload.property_flags = flags
        property_class = self.references.class_object_reference(property_class_path)

        obj = UObject(
            name,
            ObjectFlags.PUBLIC_EXPORT,
            owner.reference(),
            property_class,
            payload=payload,
            source=owner.source,
            source_location=(
                declaration.location
                if declaration.location is not None
                else owner.source_location
            ),
        )

        self.package.add_export(obj)
        if isinstance(payload, UArrayPropertyPayload):
            inner = self.create_property(
                obj,
                VariableDeclaration(
                    name=name,
                    type_ref=type_ref.arguments[0],
                    location=declaration.location,
                ),
                class_path,
                flags & ARRAY_INNER_FLAGS,
            )
            payload.inner = inner.reference()
        return obj

    def create_field(
        self,
        owner: UObject,
        declaration: VariableDeclaration,
        class_path: ReferencePath,
        next_field: ReferencePath,
    ) -> UObject:
        path = owner.reference() + declaration.name
        flags = PropertyFlags.NONE

        if VariableModifier.ATTRIBUTE in declaration.modifiers and not isinstance(
            owner.payload, UClassPayload
        ):
            msg = f"Attribute modifier must be on a class field: {path}"
            raise CompilationError(msg)

        category = NONE_NAME
        tokens = declaration.category_tokens

        if tokens is not None:
            flags |= PropertyFlags.EDIT

            if tokens:
                if (
                    len(tokens) != 1
                    or tokens[0].category is not TokenCategory.IDENTIFIER
                ):
                    msg = f"Unsupported category syntax on {path}"
                    raise CompilationError(msg)

                category = tokens[0].fname

        obj = self.create_property(owner, declaration, class_path, flags)
        if VariableModifier.PRIVATE in declaration.modifiers:
            obj.flags &= ~ObjectFlags.PUBLIC

        if VariableModifier.PROTECTED in declaration.modifiers:
            obj.flags |= ObjectFlags.PUBLIC | ObjectFlags.PROTECTED

        if not isinstance(obj.payload, UPropertyPayload):
            msg = f"Field has an invalid payload: {path}"
            raise TypeError(msg)

        obj.payload.category = category
        obj.payload.next_field = next_field
        obj.payload.array_enum = self.array_enum_reference(declaration, class_path)

        if isinstance(obj.payload, UNumericAttributePropertyPayload):
            self._link_attribute_fields(
                owner, declaration, class_path, obj, obj.payload
            )

        return obj

    def _link_attribute_fields(
        self,
        owner: UObject,
        declaration: VariableDeclaration,
        class_path: ReferencePath,
        effective: UObject,
        payload: UNumericAttributePropertyPayload,
    ) -> None:
        """Create the base value and modifier stack and link all three fields."""
        base = self.create_property(
            owner,
            VariableDeclaration(
                name=FName(f"{declaration.name}{ATTRIBUTE_BASE_VALUE_SUFFIX}"),
                type_ref=declaration.type_ref,
                location=declaration.location,
            ),
            class_path,
            PropertyFlags.CONST | PropertyFlags.ATTRIBUTE_BASE_VALUE,
        )
        stack = self.create_property(
            owner,
            VariableDeclaration(
                name=FName(f"{declaration.name}{ATTRIBUTE_MODIFIER_STACK_SUFFIX}"),
                type_ref=ATTRIBUTE_MODIFIER_STACK_TYPE,
                location=declaration.location,
            ),
            class_path,
            PropertyFlags.CONST | PropertyFlags.TRANSIENT,
        )
        base_payload = base.payload
        stack_payload = stack.payload

        if not isinstance(
            base_payload, UNumericAttributePropertyPayload
        ) or not isinstance(stack_payload, UArrayPropertyPayload):
            msg = f"Invalid attribute companion payloads for {effective.reference()}"
            raise TypeError(msg)

        base.flags &= ~ObjectFlags.PUBLIC
        stack.flags &= ~ObjectFlags.PUBLIC

        stack_payload.next_field = payload.next_field
        base_payload.next_field = stack.reference()
        payload.next_field = base.reference()

        payload.modifier_stack = stack.reference()
        payload.related_property = base.reference()
        base_payload.related_property = effective.reference()

    def array_enum_reference(
        self, declaration: VariableDeclaration, class_path: ReferencePath
    ) -> ReferencePath:
        name = declaration.array_dimension_name

        if name is None:
            return ReferencePath()

        if (
            self.context.references.find_array_dimension_constant(
                name, class_path, self.context.parents
            )
            is not None
        ):
            return ReferencePath()

        resolved = self.context.references.resolve_type(
            TypeReference(name),
            class_path,
            collect_visible_packages(self.config, self.context.packages),
            self.context.parents,
        )

        if resolved.category is not TypeCategory.ENUM:
            msg = f"Array dimension {name!r} does not resolve to an enum"
            raise NotImplementedError(msg)

        if resolved.declaration_path is None:
            msg = "Array dimension enum has no declaration path"
            raise ValueError(msg)

        return self.references.enum_reference(resolved.declaration_path)

    def type_has_instanced_objects(
        self,
        type_ref: TypeReference,
        owner_class: ReferencePath,
        modifiers: tuple[VariableModifier, ...] = (),
        active_structs: frozenset[ReferencePath] = frozenset(),
    ) -> bool:
        """Check whether a property type contains instanced object references."""
        modifiers = (*modifiers, *type_ref.modifiers)
        package_name = owner_class.get_outer().name
        config = next(
            config for config in self.context.packages if config.name == package_name
        )
        visible = collect_visible_packages(config, self.context.packages)
        resolved = self.context.references.resolve_type(
            type_ref, owner_class, visible, self.context.parents
        )

        match resolved.category:
            case TypeCategory.OBJECT:
                return VariableModifier.INSTANCED in modifiers or (
                    VariableModifier.EXPORT in modifiers
                    and VariableModifier.EDIT_INLINE in modifiers
                )

            case TypeCategory.ARRAY:
                return self.type_has_instanced_objects(
                    type_ref.arguments[0], owner_class, modifiers, active_structs
                )

            case TypeCategory.STRUCT:
                path = resolved.declaration_path

                if path is None:
                    msg = "Resolved struct has no declaration path"
                    raise ValueError(msg)

                if path in active_structs:
                    return False

                active_structs = active_structs | {path}
                hierarchy = self.context.references.struct_hierarchy(
                    path, self.context.parents, self.context.packages
                )

                for owner, declaration in hierarchy:
                    for variable in declaration.variables:
                        if self.type_has_instanced_objects(
                            variable.type_ref, owner, variable.modifiers, active_structs
                        ):
                            return True

                return False

            case _:
                return False
