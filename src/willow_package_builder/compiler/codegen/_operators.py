from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeLabel, BytecodeReference, BytecodeRelativeJump
from willow_package_builder.compiler.semantics.resolution import primitive_cast_selector
from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.expressions import NoneExpression
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier, ParameterModifier
from willow_package_builder.compiler.syntax.punctuation import Operator
from willow_package_builder.games import get_game
from willow_package_builder.upackage import CORE_FUNCTION_PATH, CORE_INTERFACE_PATH, CORE_OBJECT_PATH, FName

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import ParameterDeclaration
    from willow_package_builder.compiler.syntax.expressions import BinaryExpression, Expression, UnaryExpression
    from willow_package_builder.compiler.syntax.keyword import Keyword
    from willow_package_builder.upackage import ReferencePath

    from ._emitter import FunctionEmitter

INTERFACE_COMPARISON_NAMES: dict[Operator | Keyword, FName] = {
    Operator.EQUAL_EQUAL: FName("EqualEqual_InterfaceInterface"),
    Operator.NOT_EQUAL: FName("NotEqual_InterfaceInterface"),
}


def _emit_operator_operand(
    emitter: FunctionEmitter, expression: Expression, parameter: ParameterDeclaration, owner: ReferencePath
) -> Bytecode:
    """Emit an operator operand with its required conversion and out semantics."""
    actual = emitter.resolver.type_of(expression)
    expected = emitter.resolver.resolve_declared_type(parameter.type_ref, owner)
    script = Bytecode()

    if expected.category is TypeCategory.INTERFACE and isinstance(expression, NoneExpression):
        script += emitter.opcodes.INTERFACE_CAST
        script += BytecodeReference(emitter.builder.class_object_reference(CORE_INTERFACE_PATH))
        script += emitter.opcodes.NO_OBJECT
        return script

    if actual.category is TypeCategory.ENUM and expected.category is TypeCategory.INT:
        selector = get_game().PRIMITIVE_CAST_SELECTORS.BYTE_TO_INT
    else:
        selector = primitive_cast_selector(actual, expected)

    script.add_primitive_cast(
        emitter.emit_expression(expression, modifying=ParameterModifier.OUT in parameter.modifiers), selector
    )
    return script


def emit_binary_expression(emitter: FunctionEmitter, expression: BinaryExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_binary_expression."""
    member = emitter.resolver.resolve_operator(expression)
    operator = member.declaration

    if not operator.native_index:
        export_name = INTERFACE_COMPARISON_NAMES.get(expression.operator)
        if (
            member.owner_class == CORE_OBJECT_PATH
            and FunctionModifier.NATIVE in operator.modifiers
            and export_name is not None
            and all(
                emitter.resolver.resolve_declared_type(parameter.type_ref, member.owner_class)
                == ResolvedType(TypeCategory.INTERFACE, CORE_INTERFACE_PATH)
                for parameter in operator.parameters
            )
        ):
            outer = emitter.builder.class_object_reference(member.owner_class)
            reference = emitter.builder.ensure_import(export_name, outer, *CORE_FUNCTION_PATH.full_split())

            script = Bytecode()
            script += emitter.opcodes.FINAL_FUNCTION
            script += BytecodeReference(reference)
            script += _emit_operator_operand(emitter, expression.left, operator.parameters[0], member.owner_class)
            script += _emit_operator_operand(emitter, expression.right, operator.parameters[1], member.owner_class)
            script += emitter.opcodes.END_FUNCTION_PARAMS
            return script

        msg = f"Operator {member.owner_class}.{operator.name} has no supported call encoding"
        raise NotImplementedError(msg)

    if ParameterModifier.SKIP in operator.parameters[0].modifiers:
        msg = "Skipping the first operator argument is not implemented"
        raise NotImplementedError(msg)

    skip_end = BytecodeLabel() if ParameterModifier.SKIP in operator.parameters[1].modifiers else None

    script = Bytecode()

    with script.native_function(operator.native_index):
        script += _emit_operator_operand(emitter, expression.left, operator.parameters[0], member.owner_class)

        if skip_end is not None:
            origin = BytecodeLabel()

            script += emitter.opcodes.SKIP
            script += BytecodeRelativeJump(origin, skip_end)
            script += origin

        script += _emit_operator_operand(emitter, expression.right, operator.parameters[1], member.owner_class)

    # Must follow END_FUNCTION_PARAMS emitted by the context manager.
    if skip_end is not None:
        script += skip_end

    return script


def emit_unary_expression(emitter: FunctionEmitter, expression: UnaryExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_unary_expression."""
    script = Bytecode()
    member = emitter.resolver.resolve_unary_operator(expression)
    operator = member.declaration

    if operator.native_index is None or operator.native_index == 0:
        msg = f"Scripted unary operator calls are not supported yet: {member.owner_class}.{operator.name}"
        raise NotImplementedError(msg)

    with script.native_function(operator.native_index):
        script += _emit_operator_operand(emitter, expression.operand, operator.parameters[0], member.owner_class)

    return script
