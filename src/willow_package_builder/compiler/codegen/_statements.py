from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeReference
from willow_package_builder.compiler.semantics.builtin_members import BuiltinMember
from willow_package_builder.compiler.semantics.function_body_validator import FunctionBodyValidator
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import (
    BinaryExpression,
    CallExpression,
    IdentifierExpression,
    MemberExpression,
    NoneExpression,
)
from willow_package_builder.compiler.syntax.modifiers import ParameterModifier, VariableModifier
from willow_package_builder.compiler.syntax.statements import IfStatement, ReturnStatement
from willow_package_builder.logging import CompilationError

from . import _calls, _references, _variables

if TYPE_CHECKING:
    from collections.abc import Sequence

    from willow_package_builder.builder.classes.prepared_function import PreparedFunction
    from willow_package_builder.bytecode import LoopBlock
    from willow_package_builder.compiler.syntax.expressions import Expression
    from willow_package_builder.compiler.syntax.statements import AssignmentStatement, ExpressionStatement, Statement

    from ._emitter import FunctionEmitter


def _is_attribute_target(emitter: FunctionEmitter, expression: Expression) -> bool:
    """Check whether an assignment target is an attribute-stack property."""
    match expression:
        case IdentifierExpression():
            declaration = emitter.resolver.scope.resolve_variable(expression.name).declaration

        case MemberExpression():
            if emitter.resolver.resolve_builtin_member(expression) is not None:
                return False

            declaration = emitter.resolver.resolve_member(expression).declaration

        case _:
            return False

    return VariableModifier.ATTRIBUTE in declaration.modifiers


def emit_assignment_statement(emitter: FunctionEmitter, statement: AssignmentStatement) -> Bytecode:
    """Implement FunctionEmitter._emit_assignment_statement."""
    script = Bytecode()
    target_type = emitter.resolver.type_of(statement.target)

    value = Bytecode()
    if target_type.category is TypeCategory.INTERFACE and isinstance(statement.value, NoneExpression):
        path = target_type.declaration_path
        if path is None:
            msg = f"Interface type {target_type} has no declaration path"
            raise ValueError(msg)

        value += emitter.opcodes.INTERFACE_CAST
        value += BytecodeReference(emitter.builder.class_object_reference(path))
        value += emitter.opcodes.NO_OBJECT
    else:
        selector = emitter.resolver.assignment_cast_selector(statement)
        value.add_primitive_cast(emitter.emit_expression(statement.value), selector)

    if _is_attribute_target(emitter, statement.target):
        script += emitter.opcodes.LET_ATTRIBUTE
        script += emitter.emit_expression(statement.target, modifying=True)
        script += value
        return script

    match target_type.category:
        case TypeCategory.ARRAY:
            if (
                emitter.resolver.array_dimension_of(statement.target) != 1
                or emitter.resolver.array_dimension_of(statement.value) != 1
            ):
                msg = "Whole-array assignment currently requires dynamic arrays"
                raise NotImplementedError(msg)

            script += emitter.opcodes.LET
            script += _variables.emit_array_operand(emitter, statement.target)
            script += value
            return script

        case TypeCategory.BOOL:
            script += emitter.opcodes.LET_BOOL

        case TypeCategory.DELEGATE:
            script += emitter.opcodes.LET_DELEGATE

        case _:
            script += emitter.opcodes.LET

    script += emitter.emit_expression(statement.target, modifying=True)
    script += value
    return script


def emit_expression_statement(emitter: FunctionEmitter, statement: ExpressionStatement) -> Bytecode:
    """Implement FunctionEmitter._emit_expression_statement."""
    script = Bytecode()
    expression = statement.expression

    if isinstance(expression, CallExpression):
        builtin_call = emitter.resolver.resolve_builtin_call(expression)
        if builtin_call is not None:
            builtin, receiver = builtin_call
            if builtin is BuiltinMember.ARRAY_SORT:
                inner = _references.sort_result_property(emitter, receiver)
                script += emitter.opcodes.EAT_RETURN_VALUE
                script += BytecodeReference(inner)
                script += emitter.emit_expression(expression)
                return script

    result_type = emitter.resolver.type_of(expression)

    if result_type.category in (TypeCategory.STRING, TypeCategory.ARRAY):
        match expression:
            case CallExpression():
                property_reference = _references.call_return_property(emitter, expression)

            case BinaryExpression(left=IdentifierExpression() as target) if (
                result_type.category is TypeCategory.STRING
                and emitter.resolver.type_of(target).category is TypeCategory.STRING
            ):
                property_reference = emitter.variable_reference(target.name)

            case _:
                msg = f"Discarding this {result_type.category} expression is not implemented yet"
                raise NotImplementedError(msg)

        script += emitter.opcodes.EAT_RETURN_VALUE
        script += BytecodeReference(property_reference)

    script += emitter.emit_expression(expression)
    return script


def emit_return_statement(emitter: FunctionEmitter, statement: ReturnStatement, loops: Sequence[LoopBlock]) -> Bytecode:
    """Implement FunctionEmitter._emit_return_statement."""
    script = Bytecode()
    for loop in reversed(loops):
        if loop.iterator:
            script += emitter.opcodes.ITERATOR_POP
    script += emitter.opcodes.RETURN

    if statement.value is None:
        script += emitter.opcodes.NOTHING
    else:
        scope = emitter.resolver.scope
        return_type = emitter.resolver.resolve_declared_type(scope.function.return_type, scope.class_path)
        value_type = emitter.resolver.type_of(statement.value)
        selector = emitter.resolver.resolve_return_cast(statement.value, value_type, return_type)
        script.add_primitive_cast(emitter.emit_expression(statement.value), selector)

    return script


def _statements_return(statements: list[Statement]) -> bool:
    """Detect returns through sequential statements and complete if/else branches."""
    for statement in statements:
        match statement:
            case ReturnStatement():
                return True

            case IfStatement():
                if (
                    statement.else_statements is not None
                    and _statements_return(statement.then_statements)
                    and _statements_return(statement.else_statements)
                ):
                    return True

            case _:
                pass

    return False


def emit_body(emitter: FunctionEmitter, function: PreparedFunction) -> Bytecode:
    """Implement FunctionEmitter.emit_body."""
    body = function.body

    FunctionBodyValidator(emitter.resolver).validate(body)

    return_type = emitter.resolver.resolve_declared_type(
        emitter.resolver.scope.function.return_type, emitter.resolver.scope.class_path
    )

    always_returns = _statements_return(body.statements)

    if return_type.category is not TypeCategory.VOID and not always_returns:
        msg = "Non-void function does not return a value on every path"
        raise CompilationError(msg)

    script = Bytecode()

    for parameter, default in zip(emitter.resolver.scope.function.parameters, function.parameter_defaults, strict=True):
        if ParameterModifier.OPTIONAL not in parameter.modifiers:
            continue

        if default is None:
            script += emitter.opcodes.NOTHING
        else:
            with script.default_parameter():
                script += _calls.emit_call_argument(emitter, default, parameter, emitter.resolver.scope.class_path)

    for statement in body.statements:
        script += emitter.emit_statement(statement)

    if not always_returns:
        script += emitter.opcodes.RETURN
        script += emitter.opcodes.NOTHING

    script += emitter.opcodes.END_OF_SCRIPT
    return script
