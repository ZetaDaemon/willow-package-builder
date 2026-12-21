from abc import ABC
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import OperatorCategory, TypeReference
    from willow_package_builder.compiler.syntax.keyword import Keyword
    from willow_package_builder.compiler.syntax.punctuation import Operator
    from willow_package_builder.upackage import FName, ReferencePath


@dataclass
class Expression(ABC):
    """Representation of code that produces or refers to a value."""


@dataclass
class IntegerExpression(Expression):
    value: int


@dataclass
class EnumMemberExpression(Expression):
    enum_path: ReferencePath
    ordinal: int


@dataclass
class IdentifierExpression(Expression):
    name: FName


@dataclass
class FunctionReferenceExpression(Expression):
    """A function bound to self or an explicit receiver."""

    function_path: ReferencePath
    receiver: Expression | None = None


@dataclass
class EmptyDelegateExpression(Expression):
    """An empty delegate with a resolved signature."""

    signature_path: ReferencePath


@dataclass
class ClassLiteralExpression(Expression):
    path: ReferencePath


@dataclass
class NewExpression(Expression):
    outer: Expression | None
    object_class: Expression
    name: Expression | None = None
    flags: Expression | None = None
    template: Expression | None = None


@dataclass
class BinaryExpression(Expression):
    left: Expression
    operator: Operator | Keyword
    right: Expression


@dataclass
class DelegateComparisonExpression(Expression):
    """Equality or inequality between delegate values."""

    left: Expression
    operator: Operator
    right: Expression


@dataclass
class ConditionalExpression(Expression):
    condition: Expression
    when_true: Expression
    when_false: Expression


@dataclass
class UnaryExpression(Expression):
    operator: Operator | Keyword
    operand: Expression
    op_category: Literal[OperatorCategory.PREFIX, OperatorCategory.POSTFIX]


@dataclass
class BooleanExpression(Expression):
    value: bool


@dataclass
class FloatExpression(Expression):
    value: float


@dataclass
class VectorExpression(Expression):
    x: float
    y: float
    z: float


@dataclass
class StringExpression(Expression):
    value: str


@dataclass
class SuperExpression(Expression):
    ancestor: FName | None
    name: FName


@dataclass
class GlobalExpression(Expression):
    name: FName


@dataclass
class CallExpression(Expression):
    callee: Expression
    arguments: list[Expression | None]


@dataclass
class CastExpression(Expression):
    target: TypeReference
    operand: Expression


@dataclass
class DefaultPropertyExpression(Expression):
    class_expression: Expression | None
    name: FName


@dataclass
class MemberExpression(Expression):
    object: Expression
    name: FName


@dataclass
class SelfExpression(Expression):
    pass


@dataclass
class NoneExpression(Expression):
    pass


@dataclass
class IndexExpression(Expression):
    array: Expression
    index: Expression


@dataclass
class NameExpression(Expression):
    value: FName


@dataclass
class ArrayCountExpression(Expression):
    array: Expression
