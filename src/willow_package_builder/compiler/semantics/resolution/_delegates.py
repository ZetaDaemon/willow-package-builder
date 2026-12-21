from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.expressions import (
    BinaryExpression,
    CallExpression,
    DefaultPropertyExpression,
    DelegateComparisonExpression,
    EmptyDelegateExpression,
    Expression,
    FunctionReferenceExpression,
    IdentifierExpression,
    IndexExpression,
    MemberExpression,
    NoneExpression,
)
from willow_package_builder.compiler.syntax.punctuation import Operator
from willow_package_builder.logging import CompilationError, UnknownPropertyError

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import FunctionDeclaration
    from willow_package_builder.upackage import FName, ReferencePath

    from ._expression_resolver import ExpressionResolver


def delegate_signatures_match(
    resolver: ExpressionResolver,
    candidate: ResolvedMember[FunctionDeclaration],
    signature: ResolvedMember[FunctionDeclaration],
) -> bool:
    """Check whether two functions have matching delegate signatures.

    Compare resolved return and parameter types, fixed-array dimensions, and
    parameter modifiers. Ignore parameter names and default expressions.
    """
    candidate_function = candidate.declaration
    signature_function = signature.declaration

    candidate_return = resolver.resolve_declared_type(candidate_function.return_type, candidate.owner_class)
    signature_return = resolver.resolve_declared_type(signature_function.return_type, signature.owner_class)
    if candidate_return != signature_return:
        return False

    if len(candidate_function.parameters) != len(signature_function.parameters):
        return False

    for candidate_parameter, signature_parameter in zip(
        candidate_function.parameters, signature_function.parameters, strict=True
    ):
        candidate_type = resolver.resolve_declared_type(candidate_parameter.type_ref, candidate.owner_class)
        signature_type = resolver.resolve_declared_type(signature_parameter.type_ref, signature.owner_class)

        if (
            candidate_type != signature_type
            or candidate_parameter.array_dimension != signature_parameter.array_dimension
            or frozenset(candidate_parameter.modifiers) != frozenset(signature_parameter.modifiers)
        ):
            return False

    return True


def _unqualified_function_owner(resolver: ExpressionResolver, name: FName) -> ReferencePath | None:
    """Find the lookup class for an unqualified function binding.

    Preserve variable precedence and reject unsupported state function bindings.
    """
    try:
        resolver.scope.resolve_variable(name)
    except UnknownPropertyError:
        pass
    else:
        return None

    if resolver.resolve_state_function(name) is not None:
        msg = "Binding state functions to delegates is not implemented yet"
        raise NotImplementedError(msg)

    return resolver.scope.class_path


def _member_function_owner(resolver: ExpressionResolver, expression: MemberExpression) -> ReferencePath | None:
    """Find the lookup class for an object member function binding.

    Require a scalar object receiver and preserve variable precedence.
    """
    receiver = expression.object
    receiver_type = resolver.type_of(receiver)

    if receiver_type.category is not TypeCategory.OBJECT or resolver.array_dimension_of(receiver) != 1:
        return None

    owner = receiver_type.declaration_path
    if owner is None:
        msg = "Delegate receiver has no declaring class"
        raise ValueError(msg)

    try:
        resolver.context.references.resolve_variable(owner, expression.name, resolver.context.parents)
    except UnknownPropertyError:
        pass
    else:
        return None

    return owner


def resolve_function_reference(
    resolver: ExpressionResolver, expression: Expression, signature_path: ReferencePath | None = None
) -> FunctionReferenceExpression | None:
    """Implement ExpressionResolver.resolve_function_reference."""
    references = resolver.context.references
    parents = resolver.context.parents

    match expression:
        case IdentifierExpression(name=name):
            owner = _unqualified_function_owner(resolver, name)
            receiver = None

        case MemberExpression(object=receiver, name=name):
            owner = _member_function_owner(resolver, expression)

        case _:
            return None

    if owner is None:
        return None

    candidate = next(
        (
            ResolvedMember(declaring_class, function)
            for declaring_class, declaration in references.iter_class_hierarchy(owner, parents)
            for function in declaration.functions
            if function.name == name
        ),
        None,
    )
    if candidate is None:
        return None

    candidate_path = candidate.owner_class + candidate.declaration.name

    if signature_path is not None:
        signature_owner, signature_name = signature_path.split(require_outer=True)
        signature = references.resolve_function(signature_owner, signature_name, parents)

        if not delegate_signatures_match(resolver, candidate, signature):
            msg = f"Delegate signature mismatch\nExpected: {signature_path}; received: {candidate_path}"
            raise CompilationError(msg)

    return FunctionReferenceExpression(function_path=candidate_path, receiver=receiver)


def resolve_delegate_comparison(
    resolver: ExpressionResolver, expression: BinaryExpression
) -> DelegateComparisonExpression | None:
    """Implement ExpressionResolver.resolve_delegate_comparison."""
    operator = expression.operator
    if not isinstance(operator, Operator) or operator not in (Operator.EQUAL_EQUAL, Operator.NOT_EQUAL):
        return None

    for operand in (expression.left, expression.right):
        try:
            expected = resolver.type_of(operand)
        except UnknownPropertyError:
            continue

        if expected.category is TypeCategory.DELEGATE:
            break
    else:
        return None

    left = resolve_delegate_value(resolver, expression.left, expected)
    right = resolve_delegate_value(resolver, expression.right, expected)

    for operand in (left, right):
        actual = resolver.type_of(operand)
        if resolver.array_dimension_of(operand) != 1 or not resolver.accepts_value_type(expected, actual):
            msg = f"Delegate comparison requires compatible scalar delegates\nExpected: {expected}; received: {actual}"
            raise CompilationError(msg)

    return DelegateComparisonExpression(left, operator, right)


def resolve_delegate_value(resolver: ExpressionResolver, expression: Expression, expected: ResolvedType) -> Expression:
    """Implement ExpressionResolver.resolve_delegate_value."""
    if expected.category is not TypeCategory.DELEGATE:
        return expression

    signature_path = expected.declaration_path
    if signature_path is None:
        msg = "Expected delegate type has no signature path"
        raise ValueError(msg)

    if isinstance(expression, NoneExpression):
        return EmptyDelegateExpression(signature_path)

    binding = resolve_function_reference(resolver, expression, signature_path)
    return expression if binding is None else binding


def resolve_delegate_call(
    resolver: ExpressionResolver, expression: CallExpression
) -> ResolvedMember[FunctionDeclaration] | None:
    """Implement ExpressionResolver.resolve_delegate_call."""
    callee = expression.callee

    if resolver.resolve_static_call_class(expression) is not None:
        return None

    if not isinstance(callee, (IdentifierExpression, MemberExpression, IndexExpression, DefaultPropertyExpression)):
        return None

    if isinstance(callee, MemberExpression):
        receiver = resolver.type_of(callee.object)
        if receiver.category is not TypeCategory.OBJECT:
            return None

    try:
        delegate_type = resolver.type_of(callee)
    except UnknownPropertyError:
        return None

    if delegate_type.category is not TypeCategory.DELEGATE:
        return None

    if resolver.array_dimension_of(callee) != 1:
        msg = "Delegate invocation requires a scalar delegate"
        raise CompilationError(msg)

    signature_path = delegate_type.declaration_path
    if signature_path is None:
        msg = "Delegate call has no signature path"
        raise ValueError(msg)

    owner, name = signature_path.split(require_outer=True)
    return resolver.context.references.resolve_function(owner, name, resolver.context.parents)
