from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from willow_package_builder.compiler.syntax.expressions import (
    CallExpression,
    Expression,
    IdentifierExpression,
    MemberExpression,
)
from willow_package_builder.compiler.syntax.modifiers import ParameterModifier
from willow_package_builder.compiler.syntax.statements import FunctionBody, Statement, SwitchCase
from willow_package_builder.logging import error_context

if TYPE_CHECKING:
    from collections.abc import Callable

    from willow_package_builder.logging import SourceLocation

    from .resolution import ExpressionResolver


@dataclass
class DelegateCallLowering:
    resolver: ExpressionResolver
    make_forwarder: Callable[[ExpressionResolver, CallExpression, SourceLocation | None], CallExpression]

    def rewrite_body(self, body: FunctionBody) -> None:
        self._rewrite_fields(body, self.resolver.scope.function.location)

    def _rewrite_fields(
        self, node: Expression | Statement | SwitchCase | FunctionBody, location: SourceLocation | None
    ) -> None:
        for declaration in fields(node):
            value = getattr(node, declaration.name)
            setattr(node, declaration.name, self._rewrite_value(value, location))

    def _rewrite_value(self, value: object, location: SourceLocation | None) -> object:
        if isinstance(value, Expression):
            return self._rewrite_expression(value, location)

        if isinstance(value, (Statement, SwitchCase)):
            location = value.location or location
            if location is None:
                self._rewrite_fields(value, location)
            else:
                with error_context(location=location):
                    self._rewrite_fields(value, location)
            return value

        if isinstance(value, list):
            return [self._rewrite_value(element, location) for element in value]

        return value

    def _rewrite_expression(self, expression: Expression, location: SourceLocation | None) -> Expression:
        self._rewrite_fields(expression, location)

        if not isinstance(expression, CallExpression):
            return expression

        if self.resolver.resolve_delegate_call(expression) is None:
            return expression

        callee = expression.callee
        if isinstance(callee, IdentifierExpression):
            symbol = self.resolver.scope.resolve_variable(callee.name)
            if ParameterModifier.OUT not in symbol.declaration.modifiers:
                return expression
        elif isinstance(callee, MemberExpression):
            return expression

        return self.make_forwarder(self.resolver, expression, location)
