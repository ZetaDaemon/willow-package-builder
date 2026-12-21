from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.scope import VariableCategory
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
from willow_package_builder.compiler.syntax.expressions import IdentifierExpression, MemberExpression
from willow_package_builder.compiler.syntax.modifiers import VariableModifier
from willow_package_builder.payloads.property_payloads import UArrayPropertyPayload
from willow_package_builder.upackage import RETURN_VALUE_NAME, ReferencePath, UObject

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.expressions import CallExpression, Expression
    from willow_package_builder.upackage import FName

    from ._emitter import FunctionEmitter


def property_reference(
    emitter: FunctionEmitter,
    owner_class: ReferencePath,
    declaration: VariableDeclaration,
    *,
    declaring_struct: ReferencePath | None = None,
) -> ReferencePath:
    """Implement FunctionEmitter.property_reference."""
    if declaring_struct is None:
        outer = emitter.builder.class_object_reference(owner_class)
    else:
        outer = emitter.builder.struct_reference(declaring_struct)

    if owner_class.outer is None:
        msg = f"Expected fully qualified class, got {owner_class}"
        raise ValueError(msg)
    owner_package = owner_class.outer.name

    if owner_package == emitter.builder.config.name:
        reference = outer + declaration.name
        return emitter.builder.package.lookup_object_by_path(reference).reference()

    resolved = emitter.resolver.resolve_declared_type(declaration.type_ref, owner_class)
    property_class = emitter.builder.context.references.property_class(
        resolved, attribute=VariableModifier.ATTRIBUTE in declaration.modifiers
    )
    class_package, class_name = property_class.path.split()
    if class_package is None:
        msg = f"Expected fully qualified class, got {property_class.path}"
        raise ValueError(msg)

    return emitter.builder.ensure_import(declaration.name, outer, class_package.name, class_name)


def variable_reference(emitter: FunctionEmitter, name: FName) -> ReferencePath:
    """Implement FunctionEmitter.variable_reference."""
    symbol = emitter.resolver.scope.resolve_variable(name)
    declaration = symbol.declaration

    if symbol.category is not VariableCategory.INSTANCE:
        reference = emitter.function_object.reference() + declaration.name
        return emitter.builder.package.lookup_object_by_path(reference).reference()

    if not isinstance(declaration, VariableDeclaration):
        msg = f"Instance variable {name!r} has no VariableDeclaration"
        raise TypeError(msg)

    return property_reference(emitter, symbol.owner_class, declaration)


def sort_result_property(emitter: FunctionEmitter, receiver: Expression) -> ReferencePath:
    """Resolve the array element property used to discard a Sort result.

    Require an array variable or member whose property is exported by the
    current package.
    """
    match receiver:
        case IdentifierExpression():
            reference = emitter.variable_reference(receiver.name)

        case MemberExpression():
            member = emitter.resolver.resolve_member(receiver)
            reference = emitter.property_reference(member.owner_class, member.declaration)

        case _:
            msg = "Discarding Sort results requires an array variable or member"
            raise NotImplementedError(msg)

    obj = emitter.builder.package.lookup_object_by_path(reference)
    if not isinstance(obj, UObject) or not isinstance(obj.payload, UArrayPropertyPayload):
        msg = "Discarding Sort results requires an array property exported by this package"
        raise NotImplementedError(msg)

    return obj.payload.inner


def call_return_property(emitter: FunctionEmitter, expression: CallExpression) -> ReferencePath:
    """Resolve the property used to store and clean up a call result.

    Return an empty reference for void calls, otherwise use the current
    package's return-property export or ensure an external import.
    """
    member = emitter.resolver.resolve_call(expression)
    result_type = emitter.resolver.resolve_declared_type(member.declaration.return_type, member.owner_class)

    if result_type.category is TypeCategory.VOID:
        return ReferencePath()

    path = member.owner_class + member.declaration.name
    function_reference = emitter.builder.function_reference(path)
    owner_package = member.owner_class.get_outer().name

    if owner_package == emitter.builder.config.name:
        reference = function_reference + RETURN_VALUE_NAME
        return emitter.builder.package.lookup_object_by_path(reference).reference()

    property_class = emitter.builder.context.references.property_class(result_type)
    class_package, class_name = property_class.path.split(require_outer=True)
    return emitter.builder.ensure_import(RETURN_VALUE_NAME, function_reference, class_package.name, class_name)
