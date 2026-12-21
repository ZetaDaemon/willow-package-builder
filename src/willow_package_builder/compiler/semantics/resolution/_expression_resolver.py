from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from willow_package_builder.package_config import collect_visible_packages

from . import (
    _arrays,
    _builtins,
    _calls,
    _constants,
    _conversions,
    _delegates,
    _enums,
    _expression_types,
    _members,
    _operators,
)

if TYPE_CHECKING:
    from willow_package_builder.builder.build_context import BuildContext
    from willow_package_builder.compiler.semantics.builtin_members import BuiltinMember
    from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
    from willow_package_builder.compiler.semantics.scope import FunctionScope
    from willow_package_builder.compiler.semantics.types import ResolvedType
    from willow_package_builder.compiler.syntax.declarations import (
        FunctionDeclaration,
        OperatorCategory,
        OperatorDeclaration,
        ParameterDeclaration,
        TypeReference,
        VariableDeclaration,
    )
    from willow_package_builder.compiler.syntax.expressions import (
        ArrayCountExpression,
        BinaryExpression,
        CallExpression,
        CastExpression,
        DefaultPropertyExpression,
        DelegateComparisonExpression,
        EnumMemberExpression,
        Expression,
        FloatExpression,
        FunctionReferenceExpression,
        IndexExpression,
        IntegerExpression,
        MemberExpression,
        UnaryExpression,
    )
    from willow_package_builder.compiler.syntax.keyword import Keyword
    from willow_package_builder.compiler.syntax.punctuation import Operator
    from willow_package_builder.compiler.syntax.statements import AssignmentStatement
    from willow_package_builder.opcode import Opcode
    from willow_package_builder.upackage import FName, ReferencePath


@dataclass
class ExpressionResolver:
    """Resolve UnrealScript expressions within a function's class and local scope.

    Provide the public API for type inference, declaration lookup, operator and
    call resolution, and conversion selection. Delegate implementation to focused
    modules while owning the shared build context, scope, and lookup caches.
    """

    context: BuildContext
    scope: FunctionScope

    _visibility: dict[FName, set[FName]] = field(default_factory=dict, init=False, repr=False)
    _declared_types: dict[tuple[TypeReference | None, ReferencePath], ResolvedType] = field(
        default_factory=dict, init=False, repr=False
    )
    _binary_operators: dict[
        tuple[Operator | Keyword, ResolvedType, ResolvedType], ResolvedMember[OperatorDeclaration]
    ] = field(default_factory=dict, init=False, repr=False)
    _members: dict[tuple[ResolvedType, FName], ResolvedMember[VariableDeclaration]] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self._visibility = {
            config.name: collect_visible_packages(config, self.context.packages) for config in self.context.packages
        }

    def visible_packages(self, class_path: ReferencePath) -> set[FName]:
        """Return the cached packages visible to the class's package."""
        return self._visibility[class_path.get_outer().name]

    def resolve_declared_type(self, type_ref: TypeReference | None, owner_class: ReferencePath) -> ResolvedType:
        """Resolve a declared type in its owning class's visibility context.

        Cache results by type reference and owning class. Treat a missing type
        reference as void.
        """
        key = (type_ref, owner_class)
        cached = self._declared_types.get(key)
        if cached is not None:
            return cached

        if owner_class.outer is None:
            msg = f"Expected fully qualified class, got {owner_class}"
            raise ValueError(msg)

        resolved = self.context.references.resolve_type(
            type_ref, owner_class, self.visible_packages(owner_class), self.context.parents
        )
        self._declared_types[key] = resolved
        return resolved

    def resolve_operator(self, expression: BinaryExpression) -> ResolvedMember[OperatorDeclaration]:
        """Resolve a binary operator overload for its operand types.

        Normalize null interface comparisons and cache the selected declaration
        by operator and resolved operand types.
        """
        left, right = _operators.binary_operand_types(self, expression)
        key = (expression.operator, left, right)

        cached = self._binary_operators.get(key)
        if cached is not None:
            return cached

        resolved = _operators.resolve_operator(self, expression.operator, left, right)
        self._binary_operators[key] = resolved
        return resolved

    def type_of(self, expression: Expression) -> ResolvedType:
        """Resolve an expression's type using the current scope and declarations.

        Validate type-specific requirements such as casts, array indexing,
        construction, and conditional expressions while resolving their types.
        """
        return _expression_types.type_of(self, expression)

    def resolve_enum_value(
        self, reference: ReferencePath | FName, *, expected_enum: ReferencePath | None = None
    ) -> EnumMemberExpression | None:
        """Resolve an enum member, returning None when the reference does not match.

        Qualified references identify the enum explicitly. Bare names use the
        expected enum, when supplied, or enums in the current class hierarchy.
        Variables take precedence over enum members.
        """
        return _enums.resolve_enum_value(self, reference, expected_enum=expected_enum)

    def resolve_numeric_constant(
        self, name: FName, *, class_path: ReferencePath | None = None
    ) -> IntegerExpression | FloatExpression | None:
        """Resolve an integer or float literal constant from a class hierarchy.

        Search the current class unless class_path is supplied. Unqualified
        variables shadow constants. Return None when no constant matches.
        """
        return _constants.resolve_numeric_constant(self, name, class_path=class_path)

    def resolve_function_reference(
        self, expression: Expression, signature_path: ReferencePath | None = None
    ) -> FunctionReferenceExpression | None:
        """Resolve a function name or object member into a bound function reference.

        Check signature compatibility when signature_path is supplied. Return
        None when the expression does not identify a supported function binding.
        """
        return _delegates.resolve_function_reference(self, expression, signature_path)

    def resolve_delegate_value(self, expression: Expression, expected: ResolvedType) -> Expression:
        """Convert a function reference or None into a typed delegate expression.

        Leave the expression unchanged when the expected type is not a delegate
        or the expression already represents a value requiring later validation.
        """
        return _delegates.resolve_delegate_value(self, expression, expected)

    def resolve_delegate_comparison(self, expression: BinaryExpression) -> DelegateComparisonExpression | None:
        """Resolve and validate equality or inequality involving delegate values.

        Return None when the expression is not a delegate comparison.
        """
        return _delegates.resolve_delegate_comparison(self, expression)

    def resolve_delegate_call(self, expression: CallExpression) -> ResolvedMember[FunctionDeclaration] | None:
        """Resolve the signature invoked by a scalar delegate call.

        Return None when the call target is not a supported delegate expression.
        """
        return _delegates.resolve_delegate_call(self, expression)

    def resolve_builtin_member(self, expression: MemberExpression) -> BuiltinMember | None:
        """Identify a built-in member from its receiver type and member name.

        Return None when the expression does not reference a built-in member.
        """
        return _builtins.resolve_builtin_member(self, expression)

    def resolve_builtin_call(self, expression: CallExpression) -> tuple[BuiltinMember, Expression] | None:
        """Resolve a built-in call into its operation and receiver expression.

        Distinguish overloaded forms such as array Find by their argument count.
        Return None when the call does not target a built-in member.
        """
        return _builtins.resolve_builtin_call(self, expression)

    def resolve_array_sort_comparator(
        self, array_type: ResolvedType, comparator: Expression
    ) -> ResolvedMember[FunctionDeclaration]:
        """Resolve a named array comparator and validate its signature.

        Require two scalar parameters matching the array element type and an
        integer return value.
        """
        return _builtins.resolve_array_sort_comparator(self, array_type, comparator)

    def resolve_struct_find_field_type(self, array_type: ResolvedType, field: Expression) -> ResolvedType:
        """Resolve the scalar field searched by Find(FieldName, Value).

        Require an array of structs and a name literal identifying the field.
        Return the field's resolved type.
        """
        return _builtins.resolve_struct_find_field_type(self, array_type, field)

    def resolve_local_array_dimension(self, declaration: VariableDeclaration) -> None:
        """Resolve a local variable's named fixed-array dimension in place.

        Leave declarations without a named dimension unchanged.
        """
        _arrays.resolve_local_array_dimension(self, declaration)

    def array_dimension_of(self, expression: Expression) -> int:
        """Return the declared fixed-array dimension, or 1 for other expressions."""
        return _arrays.array_dimension_of(self, expression)

    def resolve_array_count(self, expression: ArrayCountExpression) -> int:
        """Resolve ArrayCount to a compile-time fixed-array element count.

        Reject expressions whose resolved dimension is not greater than one.
        """
        return _arrays.resolve_array_count(self, expression)

    def resolve_enum_index(self, expression: IndexExpression) -> int | None:
        """Resolve a bare enum member indexing an array dimensioned by that enum.

        Preserve variable lookup and return None when enum indexing does not
        apply. Reject unknown members of the array's dimension enum.
        """
        return _arrays.resolve_enum_index(self, expression)

    def accepts_value_type(self, expected: ResolvedType, actual: ResolvedType) -> bool:
        """Check whether an actual type is compatible without a primitive cast.

        Account for object inheritance, class bounds, and delegate signatures.
        """
        return _conversions.accepts_value_type(self, expected, actual)

    def parameter_cast_selector(
        self, expression: Expression, parameter: ParameterDeclaration, owner: ReferencePath
    ) -> Opcode | None:
        """Select a scalar argument conversion permitted by the parameter.

        Allow primitive coercion for coerce parameters and numeric conversion
        otherwise. Return None for out parameters, arrays, or no selected cast.
        """
        return _conversions.parameter_cast_selector(self, expression, parameter, owner)

    def assignment_cast_selector(self, statement: AssignmentStatement) -> Opcode | None:
        """Select an implicit numeric conversion for a scalar assignment.

        Return None for arrays or when no numeric conversion is selected.
        """
        return _conversions.assignment_cast_selector(self, statement)

    def resolve_return_cast(self, expression: Expression, source: ResolvedType, target: ResolvedType) -> Opcode | None:
        """Validate a return value and select its implicit numeric conversion.

        Return None for compatible scalar values or permitted null references.
        Raise CompilationError when the return value is incompatible.
        """
        return _conversions.resolve_return_cast(self, expression, source, target)

    def is_object_cast_target(self, name: FName) -> bool:
        """Check whether a bare name identifies a visible class cast target.

        Functions in the current class hierarchy take precedence over class
        names when distinguishing a function call from a cast.
        """
        return _conversions.is_object_cast_target(self, name)

    def resolve_object_cast(self, expression: CastExpression) -> ResolvedType:
        """Resolve and validate a scalar object or interface cast.

        Return the target type, rejecting operands and targets outside the
        supported object and interface categories.
        """
        return _conversions.resolve_object_cast(self, expression)

    def resolve_primitive_cast(self, expression: CastExpression) -> tuple[ResolvedType, Opcode | None]:
        """Resolve a scalar primitive cast and select its conversion opcode.

        Return the target type and None when the operand already has that type.
        Reject unsupported conversions and non-scalar operands.
        """
        return _conversions.resolve_primitive_cast(self, expression)

    def binary_precedence(self, name: Operator | Keyword, left: ResolvedType) -> int | None:
        """Resolve operator precedence from declarations applicable to the left operand.

        Use object comparison declarations for delegate equality and inequality.
        Return None when no operator applies, and reject conflicting precedences.
        """
        return _operators.binary_precedence(self, name, left)

    def resolve_unary_operator(self, expression: UnaryExpression) -> ResolvedMember[OperatorDeclaration]:
        """Resolve a unary operator overload for the expression's operand type."""
        return _operators.resolve_unary_operator(self, expression)

    def has_unary_operator(
        self, name: Operator | Keyword, category: Literal[OperatorCategory.PREFIX, OperatorCategory.POSTFIX]
    ) -> bool:
        """Check whether a unary operator is declared in the current class hierarchy.

        Match its name and prefix or postfix category without checking operand
        compatibility.
        """
        return _operators.has_unary_operator(self, name, category)

    def resolve_class_literal(self, path: ReferencePath) -> ReferencePath:
        """Resolve a class literal to its fully qualified path using package visibility."""
        return _calls.resolve_class_literal(self, path)

    def resolve_static_call_class(self, expression: CallExpression) -> ReferencePath | None:
        """Resolve the target class of a class-literal static call.

        Return None when the expression does not use class'Name'.static syntax.
        """
        return _calls.resolve_static_call_class(self, expression)

    def resolve_state_function(self, name: FName) -> ResolvedMember[FunctionDeclaration] | None:
        """Find a function in the active state's class hierarchy.

        Return None outside a state or when no matching state function exists.
        Reject state functions requiring unsupported direct dispatch.
        """
        return _calls.resolve_state_function(self, name)

    def resolve_unqualified_super(self, name: FName) -> ResolvedMember[FunctionDeclaration]:
        """Resolve super.Function using the current class and state context.

        Search inherited states when applicable, falling back to class function
        lookup according to the current state context.
        """
        return _calls.resolve_unqualified_super(self, name)

    def resolve_call(self, expression: CallExpression) -> ResolvedMember[FunctionDeclaration]:
        """Resolve a call target to its function declaration and declaring class.

        Handle static, delegate, global, superclass, state, and object or
        interface member calls.
        """
        return _calls.resolve_call(self, expression)

    def resolve_default_property(self, expression: DefaultPropertyExpression) -> ResolvedMember[VariableDeclaration]:
        """Resolve a property on the current or explicitly supplied class default.

        Explicit receivers must be scalar class references with an object bound.
        """
        return _members.resolve_default_property(self, expression)

    def resolve_member(self, expression: MemberExpression) -> ResolvedMember[VariableDeclaration]:
        """Resolve an object or struct field from its receiver type and name.

        Cache the declaration by resolved receiver type and field name.
        """
        receiver = self.type_of(expression.object)
        key = (receiver, expression.name)

        cached = self._members.get(key)
        if cached is not None:
            return cached

        member = _members.resolve_member(self, receiver, expression.name)
        self._members[key] = member
        return member
