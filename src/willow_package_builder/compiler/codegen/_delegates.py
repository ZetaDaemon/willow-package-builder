from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeName, BytecodeReference, PropertyType
from willow_package_builder.compiler.syntax.expressions import SelfExpression
from willow_package_builder.compiler.syntax.punctuation import Operator
from willow_package_builder.logging import CompilationError
from willow_package_builder.upackage import ReferencePath

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.expressions import (
        DelegateComparisonExpression,
        FunctionReferenceExpression,
    )

    from ._emitter import FunctionEmitter


def emit_declared_delegate_read(
    emitter: FunctionEmitter, reference: ReferencePath, signature: ReferencePath
) -> Bytecode:
    """Emit a declared delegate read with its default-function fallback."""
    script = Bytecode()
    script += emitter.opcodes.DELEGATE_PROPERTY
    script += BytecodeName(signature.name)
    script += BytecodeReference(reference)
    return script


def emit_function_reference(emitter: FunctionEmitter, expression: FunctionReferenceExpression) -> Bytecode:
    """Emit a function binding to self or an explicit receiver."""
    binding = Bytecode()
    binding += emitter.opcodes.INSTANCE_DELEGATE
    binding += BytecodeName(expression.function_path.name)

    receiver = expression.receiver
    if receiver is None or isinstance(receiver, SelfExpression):
        return binding

    script = Bytecode()
    with script.object_context(
        emitter.emit_expression(receiver), ReferencePath(), null_property_type=PropertyType.DELEGATE
    ):
        script += binding

    return script


def emit_delegate_comparison(emitter: FunctionEmitter, expression: DelegateComparisonExpression) -> Bytecode:
    """Emit delegate equality or inequality and its operand terminator."""
    match expression.operator:
        case Operator.EQUAL_EQUAL:
            opcode = emitter.opcodes.DELEGATE_EQUAL

        case Operator.NOT_EQUAL:
            opcode = emitter.opcodes.DELEGATE_NOT_EQUAL

        case _:
            msg = f"Unsupported delegate comparison operator {expression.operator}"
            raise CompilationError(msg)

    script = Bytecode()
    script += opcode
    script += emitter.emit_expression(expression.left)
    script += emitter.emit_expression(expression.right)
    script += emitter.opcodes.END_FUNCTION_PARAMS
    return script
