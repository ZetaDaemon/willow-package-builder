from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.builtin_members import (
    BUILTIN_CALL_SIGNATURES,
    BUILTIN_MEMBERS,
    BuiltinMember,
)
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import IdentifierExpression, MemberExpression, NameExpression
from willow_package_builder.logging import CompilationError

if TYPE_CHECKING:
    from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
    from willow_package_builder.compiler.semantics.types import ResolvedType
    from willow_package_builder.compiler.syntax.declarations import FunctionDeclaration
    from willow_package_builder.compiler.syntax.expressions import CallExpression, Expression

    from ._expression_resolver import ExpressionResolver


def resolve_builtin_member(resolver: ExpressionResolver, expression: MemberExpression) -> BuiltinMember | None:
    """Implement ExpressionResolver.resolve_builtin_member."""
    receiver = expression.object
    category = resolver.type_of(receiver).category
    member = BUILTIN_MEMBERS.get((category, expression.name))

    if member is not None and resolver.array_dimension_of(receiver) == 1:
        return member

    return None


def resolve_builtin_call(
    resolver: ExpressionResolver, expression: CallExpression
) -> tuple[BuiltinMember, Expression] | None:
    """Implement ExpressionResolver.resolve_builtin_call."""
    callee = expression.callee

    if not isinstance(callee, MemberExpression):
        return None

    if resolver.resolve_static_call_class(expression) is not None:
        return None

    member = resolver.resolve_builtin_member(callee)

    if member is None:
        return None

    if member is BuiltinMember.ARRAY_FIND and len(expression.arguments) == len(
        BUILTIN_CALL_SIGNATURES[BuiltinMember.ARRAY_FIND_STRUCT].arguments
    ):
        member = BuiltinMember.ARRAY_FIND_STRUCT

    if member not in BUILTIN_CALL_SIGNATURES:
        msg = f"Built-in member {callee.name} is not callable"
        raise CompilationError(msg)

    return member, callee.object


def require_builtin_arguments(expression: CallExpression, arity: int) -> list[Expression]:
    """Return arguments after requiring exactly arity values with no omissions.

    Raise CompilationError when the count differs or any argument is omitted.
    """
    arguments = [argument for argument in expression.arguments if argument is not None]

    if len(expression.arguments) != arity or len(arguments) != arity:
        msg = f"Built-in call requires {arity} arguments without omissions"
        raise CompilationError(msg)

    return arguments


def resolve_array_sort_comparator(
    resolver: ExpressionResolver, array_type: ResolvedType, comparator: Expression
) -> ResolvedMember[FunctionDeclaration]:
    """Implement ExpressionResolver.resolve_array_sort_comparator."""
    if not isinstance(comparator, IdentifierExpression):
        msg = "Sort currently requires a comparison function name"
        raise NotImplementedError(msg)

    member = resolver.context.references.resolve_function(
        resolver.scope.class_path, comparator.name, resolver.context.parents
    )
    function = member.declaration
    element_type = array_type.arguments[0]
    return_type = resolver.resolve_declared_type(function.return_type, member.owner_class)

    if len(function.parameters) != 2 or return_type.category is not TypeCategory.INT:
        msg = f"Sort comparator {comparator.name} must take two arguments and return int"
        raise CompilationError(msg)

    for parameter in function.parameters:
        parameter_type = resolver.resolve_declared_type(parameter.type_ref, member.owner_class)
        if parameter.array_dimension != 1 or parameter_type != element_type:
            msg = f"Sort comparator parameter {parameter.name} must have type {element_type}"
            raise CompilationError(msg)

    return member


def resolve_struct_find_field_type(
    resolver: ExpressionResolver, array_type: ResolvedType, field: Expression
) -> ResolvedType:
    """Implement ExpressionResolver.resolve_struct_find_field_type."""
    element = array_type.arguments[0]
    struct_path = element.declaration_path

    if element.category is not TypeCategory.STRUCT or struct_path is None:
        msg = "Find(FieldName, Value) requires an array of structs"
        raise CompilationError(msg)

    if not isinstance(field, NameExpression):
        msg = "Struct Find requires a name literal as its first argument"
        raise CompilationError(msg)

    member = resolver.context.references.resolve_struct_variable(
        struct_path, field.value, resolver.context.parents, resolver.visible_packages(struct_path.get_outer())
    )

    if member.declaration.array_dimension != 1:
        msg = f"Struct Find on fixed array field {field.value} is not implemented yet"
        raise NotImplementedError(msg)

    return resolver.resolve_declared_type(member.declaration.type_ref, member.owner_class)
