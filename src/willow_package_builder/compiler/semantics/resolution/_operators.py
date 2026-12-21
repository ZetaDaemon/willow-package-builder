from typing import TYPE_CHECKING, Literal

from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.declarations import OperatorCategory
from willow_package_builder.compiler.syntax.expressions import NoneExpression
from willow_package_builder.compiler.syntax.modifiers import ParameterModifier
from willow_package_builder.compiler.syntax.punctuation import Operator
from willow_package_builder.logging import CompilationError
from willow_package_builder.upackage import CORE_INTERFACE_PATH, CORE_OBJECT_PATH

if TYPE_CHECKING:
    from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
    from willow_package_builder.compiler.syntax.declarations import OperatorDeclaration
    from willow_package_builder.compiler.syntax.expressions import BinaryExpression, UnaryExpression
    from willow_package_builder.compiler.syntax.keyword import Keyword

    from ._expression_resolver import ExpressionResolver


def _get_binary_precedences(resolver: ExpressionResolver, name: Operator | Keyword, left: ResolvedType) -> set[int]:
    """Collect applicable binary precedences while respecting inherited overloads."""
    precedences: set[int] = set()
    seen_right_types: set[ResolvedType] = set()

    # A declaration on a derived class takes priority over an inherited
    # declaration with the same operand types.
    for owner, declaration in resolver.context.references.iter_class_hierarchy(
        resolver.scope.class_path, resolver.context.parents
    ):
        for operator in declaration.operators:
            if operator.op_category is not OperatorCategory.BINARY or operator.name != name:
                continue

            left_type = resolver.resolve_declared_type(operator.parameters[0].type_ref, owner)

            if (
                resolver.context.references.binary_operand_cost(
                    name, left, left_type, out=ParameterModifier.OUT in operator.parameters[0].modifiers
                )
                is None
            ):
                continue

            right_type = resolver.resolve_declared_type(operator.parameters[1].type_ref, owner)

            if right_type in seen_right_types:
                continue

            seen_right_types.add(right_type)

            if operator.precedence is None:
                msg = f"Binary operator {name!r} on {owner} has no precedence"
                raise CompilationError(msg)

            precedences.add(operator.precedence)

    return precedences


def binary_precedence(resolver: ExpressionResolver, name: Operator | Keyword, left: ResolvedType) -> int | None:
    """Implement ExpressionResolver.binary_precedence."""
    if left.category is TypeCategory.DELEGATE:
        if name not in (Operator.EQUAL_EQUAL, Operator.NOT_EQUAL):
            return None

        left = ResolvedType(TypeCategory.OBJECT, CORE_OBJECT_PATH)

    precedences = _get_binary_precedences(resolver, name, left)

    if not precedences:
        return None

    if len(precedences) > 1:
        msg = (
            f"Cannot determine precedence for {name!r} from "
            f"left operand type {left}; right-dependent precedence "
            "is not supported yet"
        )
        raise NotImplementedError(msg)

    return next(iter(precedences))


def resolve_unary_operator(
    resolver: ExpressionResolver, expression: UnaryExpression
) -> ResolvedMember[OperatorDeclaration]:
    """Implement ExpressionResolver.resolve_unary_operator."""
    operand = resolver.type_of(expression.operand)
    if resolver.scope.class_path.outer is None:
        msg = f"Expected fully qualified class, got {resolver.scope.class_path}"
        raise ValueError(msg)

    return resolver.context.references.resolve_unary_operator(
        expression.operator,
        expression.op_category,
        operand,
        resolver.scope.class_path,
        resolver.visible_packages(resolver.scope.class_path),
        resolver.context.parents,
    )


def has_unary_operator(
    resolver: ExpressionResolver,
    name: Operator | Keyword,
    category: Literal[OperatorCategory.PREFIX, OperatorCategory.POSTFIX],
) -> bool:
    """Implement ExpressionResolver.has_unary_operator."""
    for _, declaration in resolver.context.references.iter_class_hierarchy(
        resolver.scope.class_path, resolver.context.parents
    ):
        if any(operator.op_category is category and operator.name == name for operator in declaration.operators):
            return True

    return False


def binary_operand_types(
    resolver: ExpressionResolver, expression: BinaryExpression
) -> tuple[ResolvedType, ResolvedType]:
    """Resolve operand types, normalizing None in interface comparisons."""
    left = resolver.type_of(expression.left)
    right = resolver.type_of(expression.right)

    if expression.operator in (Operator.EQUAL_EQUAL, Operator.NOT_EQUAL):
        if left.category is TypeCategory.INTERFACE and isinstance(expression.right, NoneExpression):
            right = ResolvedType(TypeCategory.INTERFACE, CORE_INTERFACE_PATH)
        elif right.category is TypeCategory.INTERFACE and isinstance(expression.left, NoneExpression):
            left = ResolvedType(TypeCategory.INTERFACE, CORE_INTERFACE_PATH)

    return left, right


def resolve_operator(
    resolver: ExpressionResolver, name: Operator | Keyword, left: ResolvedType, right: ResolvedType
) -> ResolvedMember[OperatorDeclaration]:
    """Implement the uncached lookup for ExpressionResolver.resolve_operator."""
    class_path = resolver.scope.class_path
    if class_path.outer is None:
        msg = f"Expected fully qualified class, got {class_path}"
        raise ValueError(msg)

    return resolver.context.references.resolve_binary_operator(
        name, left, right, class_path, resolver.visible_packages(class_path), resolver.context.parents
    )
