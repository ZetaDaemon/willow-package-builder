from typing import TYPE_CHECKING

from willow_package_builder.compiler.syntax.expressions import FloatExpression, IntegerExpression
from willow_package_builder.compiler.syntax.lexer import Token, TokenCategory
from willow_package_builder.compiler.syntax.punctuation import Operator
from willow_package_builder.logging import UnknownPropertyError

if TYPE_CHECKING:
    from willow_package_builder.upackage import FName, ReferencePath

    from ._expression_resolver import ExpressionResolver


def resolve_numeric_constant(  # noqa: C901
    resolver: ExpressionResolver, name: FName, *, class_path: ReferencePath | None = None
) -> IntegerExpression | FloatExpression | None:
    """Implement ExpressionResolver.resolve_numeric_constant."""
    if class_path is None:
        try:
            resolver.scope.resolve_variable(name)
        except UnknownPropertyError:
            pass
        else:
            return None

        class_path = resolver.scope.class_path

    for owner, declaration in resolver.context.references.iter_class_hierarchy(class_path, resolver.context.parents):
        for constant in declaration.constants:
            if constant.name != name:
                continue

            match constant.value_tokens:
                case [Token(category=TokenCategory.INTEGER) as value]:
                    return IntegerExpression(int(value))

                case [sign, Token(category=TokenCategory.INTEGER) as value] if sign == Operator.SUBTRACT:
                    return IntegerExpression(-int(value))

                case [Token(category=TokenCategory.FLOAT) as value]:
                    return FloatExpression(float(value))

                case [sign, Token(category=TokenCategory.FLOAT) as value] if sign == Operator.SUBTRACT:
                    return FloatExpression(-float(value))

                case _:
                    pass

            msg = f"Constant {owner + name} must be a numeric literal in function expressions"
            raise NotImplementedError(msg)

    return None
