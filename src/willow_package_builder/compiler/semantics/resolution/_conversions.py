from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.reference_database import BUILTIN_CAST_TYPES
from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.expressions import NoneExpression
from willow_package_builder.compiler.syntax.modifiers import ParameterModifier
from willow_package_builder.games import get_game
from willow_package_builder.logging import CompilationError
from willow_package_builder.upackage import CORE_ROTATOR_PATH, CORE_VECTOR_PATH, ReferencePath

from . import _delegates

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import ParameterDeclaration
    from willow_package_builder.compiler.syntax.expressions import CastExpression, Expression
    from willow_package_builder.compiler.syntax.statements import AssignmentStatement
    from willow_package_builder.opcode import Opcode
    from willow_package_builder.upackage import FName

    from ._expression_resolver import ExpressionResolver


def _struct_cast_selector(source: ResolvedType, target: ResolvedType) -> Opcode | None:
    selectors = get_game().PRIMITIVE_CAST_SELECTORS
    match source.declaration_path, target.declaration_path:
        case source_path, target_path if source_path == CORE_ROTATOR_PATH and target_path == CORE_VECTOR_PATH:
            return selectors.ROTATOR_TO_VECTOR

        case source_path, target_path if source_path == CORE_VECTOR_PATH and target_path == CORE_ROTATOR_PATH:
            return selectors.VECTOR_TO_ROTATOR

    return None


def _string_cast_selector(source: ResolvedType) -> Opcode | None:  # noqa: C901, PLR0911
    selectors = get_game().PRIMITIVE_CAST_SELECTORS

    match source.category:
        case TypeCategory.BYTE | TypeCategory.ENUM:
            return selectors.BYTE_TO_STRING

        case TypeCategory.INT:
            return selectors.INT_TO_STRING

        case TypeCategory.BOOL:
            return selectors.BOOL_TO_STRING

        case TypeCategory.FLOAT:
            return selectors.FLOAT_TO_STRING

        case TypeCategory.OBJECT | TypeCategory.CLASS:
            return selectors.OBJECT_TO_STRING

        case TypeCategory.NAME:
            return selectors.NAME_TO_STRING

        case TypeCategory.INTERFACE:
            return selectors.INTERFACE_TO_STRING

        case TypeCategory.STRUCT:
            if source.declaration_path == CORE_VECTOR_PATH:
                return selectors.VECTOR_TO_STRING
            if source.declaration_path == CORE_ROTATOR_PATH:
                return selectors.ROTATOR_TO_STRING
            return None

        case _:
            return None


def _float_cast_selector(target: ResolvedType) -> Opcode | None:
    selectors = get_game().PRIMITIVE_CAST_SELECTORS

    match target.category:
        case TypeCategory.INT:
            return selectors.FLOAT_TO_INT
        case TypeCategory.BYTE:
            return selectors.FLOAT_TO_BYTE
        case TypeCategory.BOOL:
            return selectors.FLOAT_TO_BOOL
        case _:
            return None


def _int_cast_selector(target: ResolvedType) -> Opcode | None:
    selectors = get_game().PRIMITIVE_CAST_SELECTORS

    match target.category:
        case TypeCategory.FLOAT:
            return selectors.INT_TO_FLOAT
        case TypeCategory.BYTE:
            return selectors.INT_TO_BYTE
        case TypeCategory.BOOL:
            return selectors.INT_TO_BOOL
        case _:
            return None


def _byte_cast_selector(target: ResolvedType) -> Opcode | None:
    selectors = get_game().PRIMITIVE_CAST_SELECTORS

    match target.category:
        case TypeCategory.FLOAT:
            return selectors.BYTE_TO_FLOAT
        case TypeCategory.INT:
            return selectors.BYTE_TO_INT
        case TypeCategory.BOOL:
            return selectors.BYTE_TO_BOOL
        case _:
            return None


def _bool_cast_selector(target: ResolvedType) -> Opcode | None:
    selectors = get_game().PRIMITIVE_CAST_SELECTORS

    match target.category:
        case TypeCategory.FLOAT:
            return selectors.BOOL_TO_FLOAT
        case TypeCategory.INT:
            return selectors.BOOL_TO_INT
        case TypeCategory.BYTE:
            return selectors.BOOL_TO_BYTE
        case _:
            return None


def primitive_cast_selector(source: ResolvedType, target: ResolvedType) -> Opcode | None:  # noqa: PLR0911
    """Return the opcode for a supported primitive conversion, or None.

    Include numeric conversions, conversions to string, and conversions between
    vectors and rotators. This selects an opcode without checking whether the
    calling context permits the conversion.
    """
    if source.category is TypeCategory.STRUCT and target.category is TypeCategory.STRUCT:
        return _struct_cast_selector(source, target)

    if target.category is TypeCategory.STRING:
        return _string_cast_selector(source)

    match source.category:
        case TypeCategory.FLOAT:
            return _float_cast_selector(target)

        case TypeCategory.INT:
            return _int_cast_selector(target)

        case TypeCategory.BYTE:
            return _byte_cast_selector(target)

        case TypeCategory.BOOL:
            return _bool_cast_selector(target)

        case _:
            pass

    return None


def _delegate_accepts_value_type(resolver: ExpressionResolver, expected: ResolvedType, actual: ResolvedType) -> bool:
    expected_path = expected.declaration_path
    actual_path = actual.declaration_path
    if expected_path is None or actual_path is None:
        return False

    expected_owner, expected_name = expected_path.split(require_outer=True)
    actual_owner, actual_name = actual_path.split(require_outer=True)
    references = resolver.context.references
    parents = resolver.context.parents

    signature = references.resolve_function(expected_owner, expected_name, parents)
    candidate = references.resolve_function(actual_owner, actual_name, parents)
    return _delegates.delegate_signatures_match(resolver, candidate, signature)


def _class_accepts_value_type(resolver: ExpressionResolver, expected: ResolvedType, actual: ResolvedType) -> bool:
    if len(expected.arguments) != 1 or len(actual.arguments) != 1:
        return False

    return accepts_value_type(resolver, expected.arguments[0], actual.arguments[0])


def accepts_value_type(resolver: ExpressionResolver, expected: ResolvedType, actual: ResolvedType) -> bool:
    """Implement ExpressionResolver.accepts_value_type."""
    if expected == actual:
        return True

    if expected.category is TypeCategory.DELEGATE and actual.category is TypeCategory.DELEGATE:
        return _delegate_accepts_value_type(resolver, expected, actual)

    if expected.category is TypeCategory.CLASS and actual.category is TypeCategory.CLASS:
        return _class_accepts_value_type(resolver, expected, actual)

    if expected.category != actual.category or expected.category not in (TypeCategory.OBJECT, TypeCategory.INTERFACE):
        return False

    if expected.declaration_path is None or actual.declaration_path is None:
        return False

    context = resolver.context
    return context.references.is_subclass(actual.declaration_path, expected.declaration_path, context.parents)


def parameter_cast_selector(
    resolver: ExpressionResolver, expression: Expression, parameter: ParameterDeclaration, owner: ReferencePath
) -> Opcode | None:
    """Implement ExpressionResolver.parameter_cast_selector."""
    if (
        ParameterModifier.OUT in parameter.modifiers
        or parameter.array_dimension != 1
        or resolver.array_dimension_of(expression) != 1
    ):
        return None

    source = resolver.type_of(expression)
    target = resolver.resolve_declared_type(parameter.type_ref, owner)

    if ParameterModifier.COERCE in parameter.modifiers:
        return primitive_cast_selector(source, target)

    return implicit_numeric_cast_selector(source, target)


def implicit_numeric_cast_selector(source: ResolvedType, target: ResolvedType) -> Opcode | None:
    """Return a conversion opcode between byte, int, and float types.

    Return None when either type is outside these numeric categories or no
    conversion opcode is available.
    """
    numeric = (TypeCategory.BYTE, TypeCategory.INT, TypeCategory.FLOAT)
    if source.category in numeric and target.category in numeric:
        return primitive_cast_selector(source, target)

    return None


def assignment_cast_selector(resolver: ExpressionResolver, statement: AssignmentStatement) -> Opcode | None:
    """Implement ExpressionResolver.assignment_cast_selector."""
    if resolver.array_dimension_of(statement.target) != 1 or resolver.array_dimension_of(statement.value) != 1:
        return None

    return implicit_numeric_cast_selector(resolver.type_of(statement.value), resolver.type_of(statement.target))


def resolve_return_cast(
    resolver: ExpressionResolver, expression: Expression, source: ResolvedType, target: ResolvedType
) -> Opcode | None:
    """Implement ExpressionResolver.resolve_return_cast."""
    if resolver.array_dimension_of(expression) == 1:
        if isinstance(expression, NoneExpression) and target.category in (TypeCategory.OBJECT, TypeCategory.CLASS):
            return None

        if resolver.accepts_value_type(target, source):
            return None

        selector = implicit_numeric_cast_selector(source, target)
        if selector is not None:
            return selector

    msg = f"Return type mismatch: expected {target}, got {source}"
    raise CompilationError(msg)


def is_object_cast_target(resolver: ExpressionResolver, name: FName) -> bool:
    """Implement ExpressionResolver.is_object_cast_target."""
    class_path = resolver.scope.class_path
    references = resolver.context.references

    for _, declaration in references.iter_class_hierarchy(class_path, resolver.context.parents):
        if any(function.name == name for function in declaration.functions):
            return False

    package = class_path.get_outer().name
    return any(
        ReferencePath(package_name) + name in references.classes
        for package_name in resolver.visible_packages(class_path) | {package}
    )


def resolve_object_cast(resolver: ExpressionResolver, expression: CastExpression) -> ResolvedType:
    """Implement ExpressionResolver.resolve_object_cast."""
    target = resolver.resolve_declared_type(expression.target, resolver.scope.class_path)
    source = resolver.type_of(expression.operand)

    if (
        target.category not in (TypeCategory.OBJECT, TypeCategory.INTERFACE)
        or target.declaration_path is None
        or source.category not in (TypeCategory.OBJECT, TypeCategory.INTERFACE)
        or resolver.array_dimension_of(expression.operand) != 1
    ):
        msg = f"Cast to {target} requires a scalar object or interface and a class or interface target"
        raise CompilationError(msg)

    return target


def resolve_primitive_cast(
    resolver: ExpressionResolver, expression: CastExpression
) -> tuple[ResolvedType, Opcode | None]:
    """Implement ExpressionResolver.resolve_primitive_cast."""
    source = resolver.type_of(expression.operand)
    target = BUILTIN_CAST_TYPES[expression.target.name]

    if resolver.array_dimension_of(expression.operand) != 1:
        msg = "A primitive cast requires a scalar operand"
        raise CompilationError(msg)

    if source == target:
        return target, None

    selector = primitive_cast_selector(source, target)
    if selector is None:
        msg = f"Casting {source.category} to {target.category} is not implemented yet"
        raise NotImplementedError(msg)

    return target, selector
