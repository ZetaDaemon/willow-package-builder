from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeLabel
from willow_package_builder.compiler.semantics.resolution import implicit_numeric_cast_selector
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import MemberExpression
from willow_package_builder.logging import CompilationError, UnknownPropertyError
from willow_package_builder.upackage import ReferencePath

from . import _calls, _variables

if TYPE_CHECKING:
    from collections.abc import Sequence

    from willow_package_builder.bytecode import LoopBlock, SwitchBlock
    from willow_package_builder.compiler.syntax.statements import (
        DoUntilStatement,
        ForeachStatement,
        ForStatement,
        IfStatement,
        SwitchStatement,
        WhileStatement,
    )

    from ._emitter import FunctionEmitter

SWITCH_VALUE_SIZES: dict[TypeCategory, int] = {
    TypeCategory.BYTE: 1,
    TypeCategory.ENUM: 1,
    TypeCategory.INT: 4,
    TypeCategory.BOOL: 4,
    TypeCategory.FLOAT: 4,
    TypeCategory.NAME: 8,
    TypeCategory.OBJECT: 4,
    TypeCategory.CLASS: 4,
}


def emit_if_statement(emitter: FunctionEmitter, statement: IfStatement) -> Bytecode:
    """Implement FunctionEmitter._emit_if_statement."""
    script = Bytecode()
    condition = emitter.emit_expression(statement.condition)

    with script.if_statement(condition) as branch:
        for child in statement.then_statements:
            script += emitter.emit_statement(child)

        if statement.else_statements is not None:
            with branch.else_statement():
                for child in statement.else_statements:
                    script += emitter.emit_statement(child)

    return script


def emit_while_statement(
    emitter: FunctionEmitter,
    statement: WhileStatement,
    loops: list[LoopBlock],
    break_targets: list[LoopBlock | SwitchBlock],
) -> Bytecode:
    """Implement FunctionEmitter._emit_while_statement."""
    script = Bytecode()
    condition = emitter.emit_expression(statement.condition)

    with script.while_statement(condition) as loop:
        loops.append(loop)
        break_targets.append(loop)

        try:
            for child in statement.statements:
                script += emitter.emit_statement(child)
        finally:
            break_targets.pop()
            loops.pop()

    return script


def emit_break_statement(break_targets: Sequence[LoopBlock | SwitchBlock]) -> Bytecode:
    """Implement FunctionEmitter._emit_break_statement."""
    if not break_targets:
        msg = "Break statement must be inside a loop or switch"
        raise CompilationError(msg)

    return break_targets[-1].break_statement()


def emit_continue_statement(loops: Sequence[LoopBlock]) -> Bytecode:
    """Implement FunctionEmitter._emit_continue_statement."""
    script = Bytecode()
    if not loops:
        msg = "Continue statement must be inside a loop"
        raise CompilationError(msg)

    script += loops[-1].continue_statement()
    return script


def emit_for_statement(
    emitter: FunctionEmitter,
    statement: ForStatement,
    loops: list[LoopBlock],
    break_targets: list[LoopBlock | SwitchBlock],
) -> Bytecode:
    """Implement FunctionEmitter._emit_for_statement."""
    script = Bytecode()
    initializer = emitter.emit_statement(statement.initializer)
    condition = emitter.emit_expression(statement.condition)
    increment = emitter.emit_statement(statement.increment)

    with script.for_statement(initializer, condition, increment) as loop:
        loops.append(loop)
        break_targets.append(loop)

        try:
            for child in statement.statements:
                script += emitter.emit_statement(child)
        finally:
            break_targets.pop()
            loops.pop()

    return script


def emit_do_until_statement(
    emitter: FunctionEmitter,
    statement: DoUntilStatement,
    loops: list[LoopBlock],
    break_targets: list[LoopBlock | SwitchBlock],
) -> Bytecode:
    """Implement FunctionEmitter._emit_do_until_statement."""
    script = Bytecode()
    condition = emitter.emit_expression(statement.condition)

    with script.do_until_statement(condition) as loop:
        loops.append(loop)
        break_targets.append(loop)

        try:
            for child in statement.statements:
                script += emitter.emit_statement(child)
        finally:
            break_targets.pop()
            loops.pop()

    return script


def emit_switch_statement(
    emitter: FunctionEmitter, statement: SwitchStatement, break_targets: list[LoopBlock | SwitchBlock]
) -> Bytecode:
    """Implement FunctionEmitter._emit_switch_statement."""
    switch_type = emitter.resolver.type_of(statement.expression)
    value_size = SWITCH_VALUE_SIZES.get(switch_type.category)
    if value_size is None:
        msg = f"Switch bytecode for {switch_type} is not implemented yet"
        raise NotImplementedError(msg)

    script = Bytecode()
    expression = emitter.emit_expression(statement.expression)

    with script.switch_statement(expression, value_size) as block:
        break_targets.append(block)
        try:
            for case in statement.cases:
                value = None
                if case.value is not None:
                    value = Bytecode()
                    case_type = emitter.resolver.type_of(case.value)
                    selector = implicit_numeric_cast_selector(case_type, switch_type)
                    value.add_primitive_cast(emitter.emit_expression(case.value), selector)

                with block.case_statement(value):
                    for child in case.statements:
                        script += emitter.emit_statement(child)
        finally:
            break_targets.pop()

    return script


def emit_foreach_statement(
    emitter: FunctionEmitter,
    statement: ForeachStatement,
    loops: list[LoopBlock],
    break_targets: list[LoopBlock | SwitchBlock],
) -> Bytecode:
    """Implement FunctionEmitter._emit_foreach_statement."""
    iterator = statement.iterator
    callee = iterator.callee
    script = Bytecode()

    try:
        callee_type = emitter.resolver.type_of(callee)
    except UnknownPropertyError:
        callee_type = None

    if callee_type is not None and callee_type.category is TypeCategory.ARRAY:
        array = _variables.emit_array_operand(emitter, callee)
        item = iterator.arguments[0]
        index = iterator.arguments[1] if len(iterator.arguments) == 2 else None  # noqa: PLR2004

        if item is None:
            msg = "Array foreach requires an item output"
            raise CompilationError(msg)

        item_code = emitter.emit_expression(item)
        index_code = None if index is None else emitter.emit_expression(index)
        loop_context = script.array_foreach(array, item_code, index_code)
    else:
        skip = BytecodeLabel()
        call = _calls.emit_call_body(emitter, iterator)

        if isinstance(callee, MemberExpression):
            receiver = emitter.emit_expression(callee.object)
            contextual_call = Bytecode()
            with contextual_call.object_context(receiver, ReferencePath(), skip=skip):
                contextual_call += call
            call = contextual_call

        loop_context = script.native_foreach(call, skip=skip)

    with loop_context as loop:
        loops.append(loop)
        break_targets.append(loop)
        try:
            for child in statement.statements:
                script += emitter.emit_statement(child)
        finally:
            break_targets.pop()
            loops.pop()

    return script
