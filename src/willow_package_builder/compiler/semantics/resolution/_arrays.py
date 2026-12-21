from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.builtin_members import BuiltinMember
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.declarations import TypeReference
from willow_package_builder.compiler.syntax.expressions import (
    DefaultPropertyExpression,
    IdentifierExpression,
    IndexExpression,
    MemberExpression,
)
from willow_package_builder.logging import CompilationError, UnknownPropertyError, error_context

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
    from willow_package_builder.compiler.syntax.expressions import ArrayCountExpression, Expression

    from ._expression_resolver import ExpressionResolver


def resolve_local_array_dimension(resolver: ExpressionResolver, declaration: VariableDeclaration) -> None:
    """Implement ExpressionResolver.resolve_local_array_dimension."""
    name = declaration.array_dimension_name

    if name is None:
        return

    class_path = resolver.scope.class_path
    if class_path.outer is None:
        msg = f"Expected fully qualified class, got {class_path}"
        raise ValueError(msg)

    with error_context(source=resolver.context.loader.source_path(class_path), location=declaration.location):
        declaration.array_dimension = resolver.context.references.resolve_array_dimension(
            name, class_path, resolver.visible_packages(class_path), resolver.context.parents
        )


def array_dimension_of(resolver: ExpressionResolver, expression: Expression) -> int:
    """Implement ExpressionResolver.array_dimension_of."""
    match expression:
        case IdentifierExpression():
            declaration = resolver.scope.resolve_variable(expression.name).declaration
            return declaration.array_dimension

        case MemberExpression():
            if resolver.resolve_builtin_member(expression) is BuiltinMember.ARRAY_LENGTH:
                return 1

            return resolver.resolve_member(expression).declaration.array_dimension

        case DefaultPropertyExpression():
            return resolver.resolve_default_property(expression).declaration.array_dimension

        case _:
            return 1


def resolve_array_count(resolver: ExpressionResolver, expression: ArrayCountExpression) -> int:
    """Implement ExpressionResolver.resolve_array_count."""
    dimension = array_dimension_of(resolver, expression.array)

    if dimension <= 1:
        msg = "ArrayCount requires a fixed array"
        raise CompilationError(msg)

    return dimension


def resolve_enum_index(resolver: ExpressionResolver, expression: IndexExpression) -> int | None:
    """Implement ExpressionResolver.resolve_enum_index."""
    index = expression.index
    if not isinstance(index, IdentifierExpression):
        return None

    # Preserve ordinary variable lookup, including locals and parameters.
    try:
        resolver.scope.resolve_variable(index.name)
    except UnknownPropertyError:
        pass
    else:
        return None

    match expression.array:
        case IdentifierExpression(name=name):
            symbol = resolver.scope.resolve_variable(name)
            declaration = symbol.declaration
            owner = symbol.owner_class

        case MemberExpression() as array:
            member = resolver.resolve_member(array)
            declaration = member.declaration
            owner = member.owner_class

        case _:
            return None

    dimension_name = declaration.array_dimension_name
    if dimension_name is None:
        return None

    if (
        resolver.context.references.find_array_dimension_constant(dimension_name, owner, resolver.context.parents)
        is not None
    ):
        return None

    enum_type = resolver.resolve_declared_type(TypeReference(dimension_name), owner)
    enum_path = enum_type.declaration_path
    if enum_type.category is not TypeCategory.ENUM or enum_path is None:
        return None

    enum_owner, enum_name = enum_path.split(require_outer=True)
    enum = resolver.context.references.resolve_enum(enum_owner, enum_name, resolver.context.parents).declaration

    if index.name not in enum.members:
        msg = f"Unknown enum member {index.name} in {enum_path}"
        raise CompilationError(msg)

    return enum.members.index(index.name)
