from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.logging import CompilationError

if TYPE_CHECKING:
    from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
    from willow_package_builder.compiler.semantics.types import ResolvedType
    from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
    from willow_package_builder.compiler.syntax.expressions import DefaultPropertyExpression
    from willow_package_builder.upackage import FName

    from ._expression_resolver import ExpressionResolver


def resolve_member(
    resolver: ExpressionResolver, receiver: ResolvedType, name: FName
) -> ResolvedMember[VariableDeclaration]:
    """Implement ExpressionResolver.resolve_member."""
    if receiver.category is TypeCategory.STRUCT:
        struct_path = receiver.declaration_path
        if struct_path is None:
            msg = "Struct type has no declaration path"
            raise ValueError(msg)

        return resolver.context.references.resolve_struct_variable(
            struct_path, name, resolver.context.parents, resolver.visible_packages(struct_path.get_outer())
        )

    if receiver.category is not TypeCategory.OBJECT:
        msg = f"Member access for {receiver.category.value} is not implemented yet"
        raise NotImplementedError(msg)

    if receiver.declaration_path is None:
        msg = "Object type has no declaring class"
        raise ValueError(msg)

    return resolver.context.references.resolve_variable(receiver.declaration_path, name, resolver.context.parents)


def resolve_default_property(
    resolver: ExpressionResolver, expression: DefaultPropertyExpression
) -> ResolvedMember[VariableDeclaration]:
    """Implement ExpressionResolver.resolve_default_property."""
    if expression.class_expression is None:
        return resolver.context.references.resolve_variable(
            resolver.scope.class_path, expression.name, resolver.context.parents
        )

    receiver = resolver.type_of(expression.class_expression)

    if (
        receiver.category is not TypeCategory.CLASS
        or resolver.array_dimension_of(expression.class_expression) != 1
        or len(receiver.arguments) != 1
    ):
        msg = f"Default property access requires a scalar class reference, got {receiver}"
        raise CompilationError(msg)

    bound = receiver.arguments[0]
    if bound.category is not TypeCategory.OBJECT or bound.declaration_path is None:
        msg = f"Default property access requires a class bound, got {bound}"
        raise CompilationError(msg)

    return resolver.context.references.resolve_variable(
        bound.declaration_path, expression.name, resolver.context.parents
    )
