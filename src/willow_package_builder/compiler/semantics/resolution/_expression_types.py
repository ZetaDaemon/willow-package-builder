from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.builtin_members import BUILTIN_CALL_SIGNATURES, BuiltinMember
from willow_package_builder.compiler.semantics.reference_database import BUILTIN_CAST_TYPES
from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.declarations import TypeReference
from willow_package_builder.compiler.syntax.expressions import (
    ArrayCountExpression,
    BinaryExpression,
    BooleanExpression,
    CallExpression,
    CastExpression,
    ClassLiteralExpression,
    ConditionalExpression,
    DefaultPropertyExpression,
    DelegateComparisonExpression,
    EmptyDelegateExpression,
    EnumMemberExpression,
    Expression,
    FloatExpression,
    FunctionReferenceExpression,
    IdentifierExpression,
    IndexExpression,
    IntegerExpression,
    MemberExpression,
    NameExpression,
    NewExpression,
    NoneExpression,
    SelfExpression,
    StringExpression,
    UnaryExpression,
    VectorExpression,
)
from willow_package_builder.logging import CompilationError
from willow_package_builder.upackage import (
    CLASS_CLASS_NAME,
    CORE_OBJECT_PATH,
    CORE_VECTOR_PATH,
    ENGINE_ACTOR_PATH,
    QUERY_INTERFACE_PATH,
)

if TYPE_CHECKING:
    from ._expression_resolver import ExpressionResolver


def _type_of_class_literal(resolver: ExpressionResolver, expression: ClassLiteralExpression) -> ResolvedType:
    """Resolve the class bound represented by a class literal."""
    class_path = resolver.resolve_class_literal(expression.path)
    bound = resolver.resolve_declared_type(TypeReference(class_path), resolver.scope.class_path)
    return ResolvedType(TypeCategory.CLASS, arguments=(bound,))


def _type_of_new(resolver: ExpressionResolver, expression: NewExpression) -> ResolvedType:
    """Validate object construction and resolve its resulting class bound."""
    class_type = resolver.type_of(expression.object_class)
    if (
        class_type.category is not TypeCategory.CLASS
        or len(class_type.arguments) != 1
        or resolver.array_dimension_of(expression.object_class) != 1
    ):
        msg = "new requires a scalar class reference"
        raise CompilationError(msg)

    bound = class_type.arguments[0]
    target = bound.declaration_path
    if target is None:
        msg = "new requires a class reference with a resolved class bound"
        raise CompilationError(msg)

    references = resolver.context.references
    parents = resolver.context.parents

    if ENGINE_ACTOR_PATH in references.classes and references.is_subclass(target, ENGINE_ACTOR_PATH, parents):
        msg = f"Use Spawn to construct actor class {target}"
        raise CompilationError(msg)

    if isinstance(expression.object_class, ClassLiteralExpression):
        declaration = references.classes.get(target)
        if declaration is not None and declaration.is_abstract:
            msg = f"Cannot construct abstract class {target}"
            raise CompilationError(msg)

    if expression.outer is not None:
        outer = resolver.type_of(expression.outer)
        if (
            outer.category is not TypeCategory.OBJECT
            or outer.declaration_path is None
            or resolver.array_dimension_of(expression.outer) != 1
        ):
            msg = "new requires a scalar object as its outer"
            raise CompilationError(msg)

        within = references.resolve_within_class(target, parents, resolver.context.packages)
        if not references.is_subclass(outer.declaration_path, within, parents):
            msg = f"new {target} requires an outer of type {within}, got {outer}"
            raise CompilationError(msg)

    return bound


def _type_of_identifier(resolver: ExpressionResolver, expression: IdentifierExpression) -> ResolvedType:
    """Resolve the declared type of a scoped variable."""
    symbol = resolver.scope.resolve_variable(expression.name)
    return resolver.resolve_declared_type(symbol.declaration.type_ref, symbol.owner_class)


def _type_of_binary(resolver: ExpressionResolver, expression: BinaryExpression) -> ResolvedType:
    """Resolve the return type of a binary operator overload."""
    operator = resolver.resolve_operator(expression)

    return resolver.resolve_declared_type(operator.declaration.return_type, operator.owner_class)


def _type_of_unary(resolver: ExpressionResolver, expression: UnaryExpression) -> ResolvedType:
    """Resolve the return type of a unary operator overload."""
    operator = resolver.resolve_unary_operator(expression)

    return resolver.resolve_declared_type(operator.declaration.return_type, operator.owner_class)


def _type_of_cast(resolver: ExpressionResolver, expression: CastExpression) -> ResolvedType:
    """Resolve the target type of an object or primitive cast."""
    if expression.target.name not in BUILTIN_CAST_TYPES:
        return resolver.resolve_object_cast(expression)

    target, _ = resolver.resolve_primitive_cast(expression)
    return target


def _type_of_call(resolver: ExpressionResolver, expression: CallExpression) -> ResolvedType:
    """Resolve a call result, including built-ins and interface queries."""
    builtin_call = resolver.resolve_builtin_call(expression)

    if builtin_call is not None:
        member, receiver = builtin_call
        result = BUILTIN_CALL_SIGNATURES[member].result
        if result is None:
            return resolver.type_of(receiver).arguments[0]

        return ResolvedType(result)

    function = resolver.resolve_call(expression)

    function_path = function.owner_class + function.declaration.name
    if (
        function_path == QUERY_INTERFACE_PATH
        and len(expression.arguments) == 1
        and isinstance(expression.arguments[0], ClassLiteralExpression)
    ):
        (bound,) = resolver.type_of(expression.arguments[0]).arguments
        if bound.category is TypeCategory.INTERFACE:
            return bound

    return resolver.resolve_declared_type(function.declaration.return_type, function.owner_class)


def _type_of_default_property(resolver: ExpressionResolver, expression: DefaultPropertyExpression) -> ResolvedType:
    """Resolve the declared type of a default property."""
    member = resolver.resolve_default_property(expression)
    return resolver.resolve_declared_type(member.declaration.type_ref, member.owner_class)


def _type_of_member(resolver: ExpressionResolver, expression: MemberExpression) -> ResolvedType:
    """Resolve a member type, including array length and object Class bounds."""
    if resolver.resolve_builtin_member(expression) is BuiltinMember.ARRAY_LENGTH:
        return ResolvedType(TypeCategory.INT)

    member = resolver.resolve_member(expression)
    if member.owner_class == CORE_OBJECT_PATH and member.declaration.name == CLASS_CLASS_NAME:
        receiver = resolver.type_of(expression.object)
        if receiver.category is TypeCategory.OBJECT:
            return ResolvedType(TypeCategory.CLASS, arguments=(receiver,))

    return resolver.resolve_declared_type(member.declaration.type_ref, member.owner_class)


def _type_of_index(resolver: ExpressionResolver, expression: IndexExpression) -> ResolvedType:
    """Validate array indexing and resolve the element type."""
    if resolver.resolve_enum_index(expression) is None and (
        resolver.array_dimension_of(expression.index) != 1
        or resolver.type_of(expression.index).category not in (TypeCategory.INT, TypeCategory.BYTE, TypeCategory.ENUM)
    ):
        msg = "Array index must be a scalar int, byte, or enum"
        raise CompilationError(msg)

    array_type = resolver.type_of(expression.array)

    if resolver.array_dimension_of(expression.array) != 1:
        # A fixed array's declared type is already its element type.
        return array_type

    if array_type.category is TypeCategory.ARRAY:
        return array_type.arguments[0]

    msg = "Cannot index a value that is not an array"
    raise CompilationError(msg)


def _type_of_array_count(resolver: ExpressionResolver, expression: ArrayCountExpression) -> ResolvedType:
    """Validate ArrayCount and resolve its integer result type."""
    # Call resolve_array_count to validate the array size.
    resolver.resolve_array_count(expression)
    return ResolvedType(TypeCategory.INT)


def _type_of_conditional(resolver: ExpressionResolver, expression: ConditionalExpression) -> ResolvedType:
    """Resolve the result type of a conditional expression."""
    condition_type = resolver.type_of(expression.condition)
    if condition_type.category is not TypeCategory.BOOL:
        msg = "Conditional expression requires a bool condition"
        raise CompilationError(msg)

    true_type = resolver.type_of(expression.when_true)
    false_type = resolver.type_of(expression.when_false)

    if isinstance(expression.when_true, NoneExpression) and false_type.category is TypeCategory.OBJECT:
        return false_type

    if isinstance(expression.when_false, NoneExpression) and true_type.category is TypeCategory.OBJECT:
        return true_type

    if (
        true_type.category is TypeCategory.OBJECT
        and false_type.category is TypeCategory.OBJECT
        and true_type.declaration_path is not None
        and false_type.declaration_path is not None
        and resolver.array_dimension_of(expression.when_true) == 1
        and resolver.array_dimension_of(expression.when_false) == 1
    ):
        for owner, _ in resolver.context.references.iter_class_hierarchy(
            true_type.declaration_path, resolver.context.parents
        ):
            common_type = ResolvedType(TypeCategory.OBJECT, owner)
            if resolver.accepts_value_type(common_type, false_type):
                return common_type
        msg = f"Conditional branches must match, got {true_type} and {false_type}"
        raise CompilationError(msg)

    return true_type


def type_of(resolver: ExpressionResolver, expression: Expression) -> ResolvedType:  # noqa: C901, PLR0911, PLR0912
    """Implement ExpressionResolver.type_of."""
    match expression:
        case ClassLiteralExpression():
            return _type_of_class_literal(resolver, expression)

        case NewExpression():
            return _type_of_new(resolver, expression)

        case IntegerExpression():
            return ResolvedType(TypeCategory.INT)

        case BooleanExpression():
            return ResolvedType(TypeCategory.BOOL)

        case FloatExpression():
            return ResolvedType(TypeCategory.FLOAT)

        case StringExpression():
            return ResolvedType(TypeCategory.STRING)

        case IdentifierExpression():
            return _type_of_identifier(resolver, expression)

        case BinaryExpression():
            return _type_of_binary(resolver, expression)

        case UnaryExpression():
            return _type_of_unary(resolver, expression)

        case CastExpression():
            return _type_of_cast(resolver, expression)

        case CallExpression():
            return _type_of_call(resolver, expression)

        case DefaultPropertyExpression():
            return _type_of_default_property(resolver, expression)

        case MemberExpression():
            return _type_of_member(resolver, expression)

        case SelfExpression():
            return ResolvedType(TypeCategory.OBJECT, resolver.scope.class_path)

        case NoneExpression():
            return ResolvedType(TypeCategory.OBJECT, CORE_OBJECT_PATH)

        case IndexExpression():
            return _type_of_index(resolver, expression)

        case NameExpression():
            return ResolvedType(TypeCategory.NAME)

        case ArrayCountExpression():
            return _type_of_array_count(resolver, expression)

        case EnumMemberExpression(enum_path=path):
            return ResolvedType(TypeCategory.ENUM, path)

        case ConditionalExpression():
            return _type_of_conditional(resolver, expression)

        case VectorExpression():
            return ResolvedType(TypeCategory.STRUCT, CORE_VECTOR_PATH)

        case FunctionReferenceExpression(function_path=path):
            return ResolvedType(TypeCategory.DELEGATE, path)

        case EmptyDelegateExpression(signature_path=path):
            return ResolvedType(TypeCategory.DELEGATE, path)

        case DelegateComparisonExpression():
            return ResolvedType(TypeCategory.BOOL)

        case _:
            msg = f"Unsupported expression type: {type(expression).__name__}"
            raise NotImplementedError(msg)
