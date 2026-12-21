from dataclasses import dataclass
from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.builtin_members import BUILTIN_CALL_SIGNATURES, BuiltinMember
from willow_package_builder.compiler.semantics.resolution import (
    implicit_numeric_cast_selector,
    require_builtin_arguments,
)
from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
from willow_package_builder.compiler.syntax.expressions import (
    ArrayCountExpression,
    BinaryExpression,
    CallExpression,
    CastExpression,
    ConditionalExpression,
    DefaultPropertyExpression,
    DelegateComparisonExpression,
    Expression,
    FunctionReferenceExpression,
    GlobalExpression,
    IdentifierExpression,
    IndexExpression,
    MemberExpression,
    NewExpression,
    NoneExpression,
    SelfExpression,
    SuperExpression,
    UnaryExpression,
)
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier, ParameterModifier, VariableModifier
from willow_package_builder.compiler.syntax.statements import (
    AssignmentStatement,
    BreakStatement,
    ContinueStatement,
    DoUntilStatement,
    EmptyStatement,
    ExpressionStatement,
    ForeachStatement,
    ForStatement,
    FunctionBody,
    IfStatement,
    ReturnStatement,
    Statement,
    SwitchStatement,
    WhileStatement,
)
from willow_package_builder.logging import CompilationError, UnknownPropertyError, error_context
from willow_package_builder.upackage import CORE_OBJECT_PATH, FName

from .scope import VariableCategory
from .types import ResolvedType, TypeCategory

if TYPE_CHECKING:
    from willow_package_builder.upackage import ReferencePath

    from .resolution import ExpressionResolver

BASE_CLASS_PARAMETER = FName("BaseClass")


@dataclass
class FunctionBodyValidator:
    resolver: ExpressionResolver

    def require_writable(self, expression: Expression) -> None:
        match expression:
            case IdentifierExpression():
                symbol = self.resolver.scope.resolve_variable(expression.name)
                declaration = symbol.declaration
                owner = symbol.owner_class

            case MemberExpression():
                self.validate_expression(expression)
                if self.resolver.type_of(expression.object).category is TypeCategory.STRUCT:
                    self.require_writable(expression.object)

                member = self.resolver.resolve_member(expression)
                declaration = member.declaration
                owner = member.owner_class

            case IndexExpression():
                self.validate_expression(expression)
                self.require_writable(expression.array)
                return

            case _:
                msg = "Assignment destination must be a writable variable"
                raise CompilationError(msg)

        if VariableModifier.PRIVATE_WRITE in declaration.modifiers and owner != self.resolver.scope.class_path:
            msg = f"Cannot modify privatewrite variable {owner}.{declaration.name}"
            raise CompilationError(msg)

        if isinstance(declaration, VariableDeclaration) and VariableModifier.PROTECTED_WRITE in declaration.modifiers:
            current_class = self.resolver.scope.class_path
            allowed = any(
                ancestor == owner
                for ancestor, _ in self.resolver.context.references.iter_class_hierarchy(
                    current_class, self.resolver.context.parents
                )
            )

            if not allowed:
                msg = f"Cannot modify protectedwrite variable {owner}.{declaration.name}"
                raise CompilationError(msg)

    def _validate_identifier(self, expression: IdentifierExpression) -> None:
        symbol = self.resolver.scope.resolve_variable(expression.name)

        if (
            FunctionModifier.STATIC in self.resolver.scope.function.modifiers
            and symbol.category is VariableCategory.INSTANCE
        ):
            msg = f"Static function cannot directly access instance variable {expression.name!r}"
            raise CompilationError(msg)

    def _validate_binary(self, expression: BinaryExpression) -> None:
        self.validate_expression(expression.left)
        self.validate_expression(expression.right)

        operator = self.resolver.resolve_operator(expression)

        for parameter, argument in zip(
            operator.declaration.parameters, (expression.left, expression.right), strict=True
        ):
            if ParameterModifier.OUT in parameter.modifiers:
                self.require_writable(argument)

    def _validate_unary(self, expression: UnaryExpression) -> None:
        self.validate_expression(expression.operand)

        operator = self.resolver.resolve_unary_operator(expression)
        parameter = operator.declaration.parameters[0]

        if ParameterModifier.OUT in parameter.modifiers:
            self.require_writable(expression.operand)

    def _validate_default_property(self, expression: DefaultPropertyExpression) -> None:
        if expression.class_expression is not None:
            self.validate_expression(expression.class_expression)

    def _validate_self(self, _expression: SelfExpression) -> None:
        if FunctionModifier.STATIC in self.resolver.scope.function.modifiers:
            msg = "Cannot use self in a static function"
            raise CompilationError(msg)

    def _validate_index(self, expression: IndexExpression) -> None:
        self.validate_expression(expression.array)
        if self.resolver.resolve_enum_index(expression) is None:
            self.validate_expression(expression.index)

    def _validate_conditional(self, expression: ConditionalExpression) -> None:
        for operand in (expression.condition, expression.when_true, expression.when_false):
            self.validate_expression(operand)
            if self.resolver.array_dimension_of(operand) != 1:
                msg = "Conditional operands cannot be whole fixed arrays"
                raise CompilationError(msg)

    def _validate_new(self, expression: NewExpression) -> None:
        self.validate_expression(expression.object_class)
        for operand in (expression.outer, expression.name, expression.flags, expression.template):
            if operand is not None:
                self.validate_expression(operand)

        for operand, expected, label in (
            (expression.name, TypeCategory.STRING, "name"),
            (expression.flags, TypeCategory.INT, "flags"),
        ):
            if operand is None:
                continue

            actual = self.resolver.type_of(operand)
            if actual.category is not expected or self.resolver.array_dimension_of(operand) != 1:
                msg = f"new {label} expects a scalar {expected.value}, got {actual}"
                raise CompilationError(msg)

        if expression.template is not None:
            template_type = self.resolver.type_of(expression.template)
            target_type = self.resolver.type_of(expression)
            if self.resolver.array_dimension_of(expression.template) != 1 or (
                not isinstance(expression.template, NoneExpression)
                and not self.resolver.accepts_value_type(target_type, template_type)
            ):
                msg = f"new template expects {target_type}, got {template_type}"
                raise CompilationError(msg)

    def _validate_function_reference(self, expression: FunctionReferenceExpression) -> None:
        receiver = expression.receiver
        if receiver is not None:
            self.validate_expression(receiver)
        elif FunctionModifier.STATIC in self.resolver.scope.function.modifiers:
            msg = "Static function cannot bind a delegate to implicit self"
            raise CompilationError(msg)

    def validate_expression(self, expression: Expression) -> ResolvedType:  # noqa: C901, PLR0912
        match expression:
            case IdentifierExpression():
                self._validate_identifier(expression)

            case BinaryExpression():
                self._validate_binary(expression)

            case UnaryExpression():
                self._validate_unary(expression)

            case CastExpression():
                self.validate_expression(expression.operand)

            case CallExpression():
                self._validate_call(expression)

            case DefaultPropertyExpression():
                self._validate_default_property(expression)

            case MemberExpression():
                self.validate_expression(expression.object)

            case SelfExpression():
                self._validate_self(expression)

            case IndexExpression():
                self._validate_index(expression)

            case ArrayCountExpression():
                self.validate_expression(expression.array)

            case ConditionalExpression():
                self._validate_conditional(expression)

            case NewExpression():
                self._validate_new(expression)

            case FunctionReferenceExpression():
                self._validate_function_reference(expression)

            case DelegateComparisonExpression():
                self._validate_delegate_comparison(expression)

            case _:
                pass

        return self.resolver.type_of(expression)

    def _validate_switch(self, statement: SwitchStatement, return_type: ResolvedType) -> None:
        switch_type = self.validate_expression(statement.expression)

        if (
            switch_type.category in (TypeCategory.VOID, TypeCategory.ARRAY)
            or self.resolver.array_dimension_of(statement.expression) != 1
        ):
            msg = f"Switch requires a scalar value, got {switch_type}"
            raise CompilationError(msg)

        scope = self.resolver.scope
        source = self.resolver.context.loader.source_path(scope.class_path)

        for index, case in enumerate(statement.cases):
            with error_context(source=source, location=case.location):
                if case.value is None:
                    if index != len(statement.cases) - 1:
                        msg = "Default must be the last label in a switch"
                        raise CompilationError(msg)
                else:
                    case_type = self.validate_expression(case.value)

                    null_reference = isinstance(case.value, NoneExpression) and switch_type.category in (
                        TypeCategory.OBJECT,
                        TypeCategory.CLASS,
                        TypeCategory.INTERFACE,
                    )

                    compatible = (
                        null_reference
                        or self.resolver.accepts_value_type(switch_type, case_type)
                        or implicit_numeric_cast_selector(case_type, switch_type) is not None
                    )

                    if self.resolver.array_dimension_of(case.value) != 1 or not compatible:
                        msg = f"Switch case expects {switch_type}, got {case_type}"
                        raise CompilationError(msg)

                for child in case.statements:
                    self.validate_statement(child, return_type)

    def _validate_assignment(self, statement: AssignmentStatement) -> None:
        target = statement.target

        if (
            isinstance(target, MemberExpression)
            and self.resolver.resolve_builtin_member(target) is BuiltinMember.ARRAY_LENGTH
        ):
            self.require_writable(target.object)
        else:
            self.require_writable(target)

        target_type = self.validate_expression(statement.target)
        statement.value = self.resolver.resolve_delegate_value(statement.value, target_type)
        value_type = self.validate_expression(statement.value)

        if (
            isinstance(statement.value, NoneExpression)
            and target_type.category in (TypeCategory.OBJECT, TypeCategory.CLASS, TypeCategory.INTERFACE)
            and self.resolver.array_dimension_of(statement.target) == 1
        ):
            return

        if (
            not self.resolver.accepts_value_type(target_type, value_type)
            and self.resolver.assignment_cast_selector(statement) is None
        ):
            msg = f"Assignment type mismatch: destination expects {target_type}, got {value_type}"
            raise CompilationError(msg)

    def _validate_return(self, statement: ReturnStatement, return_type: ResolvedType) -> None:
        if statement.value is None:
            if return_type.category is not TypeCategory.VOID:
                msg = "Non-void function requires a return value"
                raise CompilationError(msg)
            return

        if return_type.category is TypeCategory.VOID:
            msg = "Void function cannot return a value"
            raise CompilationError(msg)

        statement.value = self.resolver.resolve_delegate_value(statement.value, return_type)
        value_type = self.validate_expression(statement.value)

        self.resolver.resolve_return_cast(statement.value, value_type, return_type)

    def _validate_if(self, statement: IfStatement, return_type: ResolvedType) -> None:
        condition_type = self.validate_expression(statement.condition)

        if condition_type.category is not TypeCategory.BOOL:
            msg = f"If condition must be bool, got {condition_type}"
            raise CompilationError(msg)

        for child in statement.then_statements:
            self.validate_statement(child, return_type)

        if statement.else_statements is not None:
            for child in statement.else_statements:
                self.validate_statement(child, return_type)

    def _validate_while(self, statement: WhileStatement, return_type: ResolvedType) -> None:
        condition_type = self.validate_expression(statement.condition)

        if condition_type.category is not TypeCategory.BOOL:
            msg = f"While condition must be bool, got {condition_type}"
            raise CompilationError(msg)

        for child in statement.statements:
            self.validate_statement(child, return_type)

    def _validate_for(self, statement: ForStatement, return_type: ResolvedType) -> None:
        self.validate_statement(statement.initializer, return_type)

        condition_type = self.validate_expression(statement.condition)

        if condition_type.category is not TypeCategory.BOOL:
            msg = f"For condition must be bool, got {condition_type}"
            raise CompilationError(msg)

        self.validate_statement(statement.increment, return_type)

        for child in statement.statements:
            self.validate_statement(child, return_type)

    def _validate_do_until(self, statement: DoUntilStatement, return_type: ResolvedType) -> None:
        for child in statement.statements:
            self.validate_statement(child, return_type)

        condition_type = self.validate_expression(statement.condition)

        if condition_type.category is not TypeCategory.BOOL:
            msg = f"Until condition must be bool, got {condition_type}"
            raise CompilationError(msg)

    def _validate_statement(self, statement: Statement, return_type: ResolvedType) -> None:
        match statement:
            case EmptyStatement() | BreakStatement() | ContinueStatement():
                pass

            case AssignmentStatement():
                self._validate_assignment(statement)

            case ReturnStatement():
                self._validate_return(statement, return_type)

            case ExpressionStatement():
                self.validate_command_expression(statement.expression)

            case SwitchStatement():
                self._validate_switch(statement, return_type)

            case IfStatement():
                self._validate_if(statement, return_type)

            case WhileStatement():
                self._validate_while(statement, return_type)

            case ForStatement():
                self._validate_for(statement, return_type)

            case ForeachStatement():
                self._validate_foreach(statement, return_type)

            case DoUntilStatement():
                self._validate_do_until(statement, return_type)

            case _:
                msg = f"Unsupported statement type: {type(statement).__name__}"
                raise TypeError(msg)

    def validate_statement(self, statement: Statement, return_type: ResolvedType) -> None:
        scope = self.resolver.scope
        source = self.resolver.context.loader.source_path(scope.class_path)

        with error_context(source=source, location=statement.location):
            self._validate_statement(statement, return_type)

    def validate(self, body: FunctionBody) -> None:
        scope = self.resolver.scope
        source = self.resolver.context.loader.source_path(scope.class_path)

        with error_context(source=source, location=scope.function.location):
            # Resolve declared types even when the variables are unused.
            for declaration in (*scope.function.parameters, *body.function_locals):
                with error_context(source=source, location=declaration.location):
                    self.resolver.resolve_declared_type(declaration.type_ref, scope.class_path)

            return_type = self.resolver.resolve_declared_type(scope.function.return_type, scope.class_path)

            for statement in body.statements:
                self.validate_statement(statement, return_type)

    def _validate_call_command(self, expression: CallExpression) -> None:
        match self.resolver.resolve_builtin_call(expression):
            case ((BuiltinMember.ARRAY_FIND | BuiltinMember.ARRAY_FIND_STRUCT), _):
                msg = "Array Find result must be used"
                raise CompilationError(msg)

            case _:
                pass

    def validate_command_expression(self, expression: Expression) -> None:
        self.validate_expression(expression)

        match expression:
            case CallExpression():
                self._validate_call_command(expression)
                return

            case UnaryExpression():
                operator = self.resolver.resolve_unary_operator(expression)

            case BinaryExpression():
                operator = self.resolver.resolve_operator(expression)

            case _:
                msg = "Expression has no effect"
                raise CompilationError(msg)

        if not any(ParameterModifier.OUT in parameter.modifiers for parameter in operator.declaration.parameters):
            msg = "Expression has no effect"
            raise CompilationError(msg)

    def _validate_call(self, expression: CallExpression) -> None:
        builtin_call = self.resolver.resolve_builtin_call(expression)

        if builtin_call is not None:
            builtin, receiver = builtin_call
            receiver_type = self.validate_expression(receiver)

            signature = BUILTIN_CALL_SIGNATURES[builtin]

            if signature.mutates_receiver:
                self.require_writable(receiver)

            arguments = require_builtin_arguments(expression, len(signature.arguments))

            if builtin is BuiltinMember.ARRAY_SORT:
                self.resolver.resolve_array_sort_comparator(receiver_type, arguments[0])
                return

            if builtin is BuiltinMember.ARRAY_FIND_STRUCT:
                field, _ = arguments
                expected_types = (
                    ResolvedType(TypeCategory.NAME),
                    self.resolver.resolve_struct_find_field_type(receiver_type, field),
                )
            else:
                expected_types = tuple(
                    receiver_type.arguments[0] if category is None else ResolvedType(category)
                    for category in signature.arguments
                )

            for argument, expected in zip(arguments, expected_types, strict=True):
                actual = self.validate_expression(argument)

                if not self.resolver.accepts_value_type(expected, actual):
                    msg = f"Array {builtin.name} expects {expected}, got {actual}"
                    raise CompilationError(msg)

            return

        member = self.resolver.resolve_call(expression)
        function = member.declaration

        scope = self.resolver.scope
        path = member.owner_class + function.name

        if self.resolver.resolve_delegate_call(expression) is not None:
            self.validate_expression(expression.callee)
        else:
            match expression.callee:
                case MemberExpression() if self.resolver.resolve_static_call_class(expression) is None:
                    self.validate_expression(expression.callee.object)

                case IdentifierExpression() | SuperExpression() | GlobalExpression():
                    if (
                        FunctionModifier.STATIC in scope.function.modifiers
                        and FunctionModifier.STATIC not in function.modifiers
                    ):
                        msg = f"Static function cannot directly call instance function {path}"
                        raise CompilationError(msg)

                case _:
                    pass

        parameters = function.parameters
        arguments = expression.arguments

        if len(arguments) > len(parameters):
            msg = f"{path} accepts {len(parameters)} arguments, got {len(arguments)}"
            raise CompilationError(msg)

        missing = parameters[len(arguments) :]

        if any(ParameterModifier.OPTIONAL not in parameter.modifiers for parameter in missing):
            msg = f"Missing required arguments for {path}"
            raise CompilationError(msg)

        iterator_filter: ResolvedType | None = None
        iterator_output_type: ResolvedType | None = None

        for index, (parameter, supplied_argument) in enumerate(
            zip(parameters[: len(arguments)], arguments, strict=True)
        ):
            if supplied_argument is None:
                if ParameterModifier.OPTIONAL not in parameter.modifiers:
                    msg = f"Required parameter {parameter.name!r} of {path} cannot be omitted"
                    raise CompilationError(msg)

                continue

            parameter_type = self.resolver.resolve_declared_type(parameter.type_ref, member.owner_class)
            argument = self.resolver.resolve_delegate_value(supplied_argument, parameter_type)
            arguments[index] = argument
            argument_type = self.validate_expression(argument)

            dimension = self.resolver.array_dimension_of(argument)

            if dimension != parameter.array_dimension:
                msg = (
                    f"Argument {parameter.name!r} of {path} requires array dimension "
                    f"{parameter.array_dimension}, got {dimension}"
                )
                raise CompilationError(msg)

            if (
                index == 0
                and parameter.name == BASE_CLASS_PARAMETER
                and FunctionModifier.NATIVE in function.modifiers
                and FunctionModifier.ITERATOR in function.modifiers
                and ParameterModifier.OUT not in parameter.modifiers
                and dimension == 1
                and parameter_type.category is TypeCategory.CLASS
                and len(parameter_type.arguments) == 1
                and argument_type.category is TypeCategory.CLASS
                and len(argument_type.arguments) == 1
            ):
                iterator_filter = parameter_type
                iterator_output_type = argument_type.arguments[0]

            if ParameterModifier.OUT in parameter.modifiers:
                if ParameterModifier.CONST not in parameter.modifiers:
                    self.require_writable(argument)
                elif FunctionModifier.NATIVE not in function.modifiers:
                    self.require_addressable(argument)

                accepts_filtered_output = (
                    index == 1
                    and dimension == 1
                    and ParameterModifier.CONST not in parameter.modifiers
                    and iterator_filter is not None
                    and iterator_output_type is not None
                    and parameter_type.category is TypeCategory.OBJECT
                    and parameter_type == iterator_filter.arguments[0]
                    and argument_type.category is TypeCategory.OBJECT
                    and self.resolver.accepts_value_type(parameter_type, argument_type)
                    and self.resolver.accepts_value_type(argument_type, iterator_output_type)
                )

                if argument_type != parameter_type and not accepts_filtered_output:
                    msg = f"Out argument {parameter.name!r} of {path} requires {parameter_type}, got {argument_type}"
                    raise CompilationError(msg)
            elif (
                isinstance(argument, NoneExpression)
                and dimension == 1
                and parameter_type.category in (TypeCategory.OBJECT, TypeCategory.CLASS)
            ):
                continue

            elif (
                not self.resolver.accepts_value_type(parameter_type, argument_type)
                and self.resolver.parameter_cast_selector(argument, parameter, member.owner_class) is None
            ):
                msg = f"Argument {parameter.name} of {path} expects {parameter_type}, got {argument_type}"
                raise CompilationError(msg)

    def validate_parameter_defaults(self, defaults: list[Expression | None]) -> None:
        scope = self.resolver.scope

        for index, (parameter, expression) in enumerate(zip(scope.function.parameters, defaults, strict=True)):
            if expression is None:
                continue

            expected = self.resolver.resolve_declared_type(parameter.type_ref, scope.class_path)
            resolved_expression = self.resolver.resolve_delegate_value(expression, expected)
            defaults[index] = resolved_expression
            actual = self.validate_expression(resolved_expression)

            if (
                not self.resolver.accepts_value_type(expected, actual)
                and self.resolver.parameter_cast_selector(resolved_expression, parameter, scope.class_path) is None
            ):
                msg = (
                    f"Default for parameter {parameter.name!r} of "
                    f"{scope.class_path}.{scope.function.name} requires "
                    f"{expected}, got {actual}"
                )
                raise CompilationError(msg)

    def can_access_protected(self, owner: ReferencePath) -> bool:
        references = self.resolver.context.references
        parents = self.resolver.context.parents
        packages = self.resolver.context.packages
        current = self.resolver.scope.class_path
        visited: set[ReferencePath] = set()

        while current != CORE_OBJECT_PATH:
            key = current

            if key in visited:
                msg = f"Circular within hierarchy at {current}"
                raise CompilationError(msg)

            visited.add(key)

            if references.is_subclass(current, owner, parents):
                return True

            current = references.resolve_within_class(current, parents, packages)

        return references.is_subclass(current, owner, parents)

    def _validate_foreach(self, statement: ForeachStatement, return_type: ResolvedType) -> None:
        iterator = statement.iterator
        array = iterator.callee

        try:
            array_type = self.validate_expression(array)
        except UnknownPropertyError:
            array_type = None

        if array_type is None or array_type.category is not TypeCategory.ARRAY:
            member = self.resolver.resolve_call(iterator)
            modifiers = member.declaration.modifiers

            if FunctionModifier.NATIVE not in modifiers or FunctionModifier.ITERATOR not in modifiers:
                path = member.owner_class + member.declaration.name
                msg = f"foreach requires a native iterator function, got {path}"
                raise CompilationError(msg)

            self._validate_call(iterator)
            for child in statement.statements:
                self.validate_statement(child, return_type)
            return

        if self.resolver.array_dimension_of(array) != 1:
            msg = "foreach requires a single dynamic array"
            raise CompilationError(msg)

        arguments = iterator.arguments
        if not 1 <= len(arguments) <= 2 or arguments[0] is None:
            msg = "Array foreach requires an item output and accepts an optional index output"
            raise CompilationError(msg)

        item = arguments[0]
        index = arguments[1] if len(arguments) == 2 else None
        outputs = [(item, array_type.arguments[0])]

        if index is not None:
            outputs.append((index, ResolvedType(TypeCategory.INT)))

        for output, expected in outputs:
            self.require_writable(output)
            actual = self.validate_expression(output)

            if actual != expected or self.resolver.array_dimension_of(output) != 1:
                msg = f"Array foreach output must be a single value of type {expected}"
                raise CompilationError(msg)

        for child in statement.statements:
            self.validate_statement(child, return_type)

    def require_addressable(self, expression: Expression) -> None:
        """Require existing storage without checking write permissions."""
        match expression:
            case IdentifierExpression() | DefaultPropertyExpression():
                return

            case MemberExpression():
                self.resolver.resolve_member(expression)
                if self.resolver.type_of(expression.object).category is TypeCategory.STRUCT:
                    self.require_addressable(expression.object)
                return

            case IndexExpression():
                self.require_addressable(expression.array)
                return

            case _:
                msg = (
                    "A const out argument to a scripted function must reference "
                    "a variable; store the expression in a local first"
                )
                raise CompilationError(msg)

    def _validate_delegate_comparison(self, expression: DelegateComparisonExpression) -> None:
        self.validate_expression(expression.left)
        self.validate_expression(expression.right)
