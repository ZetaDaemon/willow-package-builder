from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeLabel, BytecodeReference, BytecodeRelativeJump
from willow_package_builder.compiler.semantics.reference_database import BUILTIN_CAST_TYPES
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.games import get_game

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.expressions import CastExpression, ConditionalExpression, NewExpression

    from ._emitter import FunctionEmitter


def emit_cast_expression(emitter: FunctionEmitter, expression: CastExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_cast_expression."""
    if expression.target.name not in BUILTIN_CAST_TYPES:
        target = emitter.resolver.resolve_object_cast(expression)
        path = target.declaration_path
        if path is None:
            msg = f"Cast target {target} has no declaration path"
            raise ValueError(msg)

        source = emitter.resolver.type_of(expression.operand)
        operand = emitter.emit_expression(expression.operand)

        if source.category is TypeCategory.INTERFACE:
            converted = Bytecode()
            converted.add_primitive_cast(operand, get_game().PRIMITIVE_CAST_SELECTORS.INTERFACE_TO_OBJECT)
            operand = converted

        script = Bytecode()
        script += (
            emitter.opcodes.INTERFACE_CAST
            if target.category is TypeCategory.INTERFACE
            else emitter.opcodes.DYNAMIC_CAST
        )
        script += BytecodeReference(emitter.builder.class_object_reference(path))
        script += operand
        return script

    _, selector = emitter.resolver.resolve_primitive_cast(expression)
    operand = emitter.emit_expression(expression.operand)
    if selector is None:
        return operand

    script = Bytecode()
    script.add_primitive_cast(operand, selector)
    return script


def emit_new_expression(emitter: FunctionEmitter, expression: NewExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_new_expression."""
    script = Bytecode()
    script += emitter.opcodes.NEW

    for operand in (expression.outer, expression.name, expression.flags, expression.object_class, expression.template):
        if operand is None:
            script += emitter.opcodes.NOTHING
        else:
            script += emitter.emit_expression(operand)

    return script


def emit_conditional_expression(emitter: FunctionEmitter, expression: ConditionalExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_conditional_expression."""
    true_start = BytecodeLabel()
    true_end = BytecodeLabel()
    false_start = BytecodeLabel()
    false_end = BytecodeLabel()

    script = Bytecode()
    script += emitter.opcodes.CONDITIONAL
    script += emitter.emit_expression(expression.condition)
    script += BytecodeRelativeJump(true_start, true_end)
    script += true_start
    script += emitter.emit_expression(expression.when_true)
    script += true_end
    script += BytecodeRelativeJump(false_start, false_end)
    script += false_start
    script += emitter.emit_expression(expression.when_false)
    script += false_end
    return script
