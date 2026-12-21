from typing import TYPE_CHECKING

from willow_package_builder.bytecode import (
    Bytecode,
    BytecodeLabel,
    BytecodeName,
    BytecodeReference,
    BytecodeRelativeJump,
)
from willow_package_builder.compiler.semantics.builtin_members import BUILTIN_CALL_SIGNATURES, BuiltinMember
from willow_package_builder.compiler.semantics.resolution import require_builtin_arguments
from willow_package_builder.compiler.semantics.scope import VariableCategory
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import (
    GlobalExpression,
    IdentifierExpression,
    MemberExpression,
    SuperExpression,
)
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier, ParameterModifier

from . import _references, _variables

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import ParameterDeclaration
    from willow_package_builder.compiler.syntax.expressions import CallExpression, Expression
    from willow_package_builder.upackage import FName, ReferencePath

    from ._emitter import FunctionEmitter


def _emit_delegate_call_header(emitter: FunctionEmitter, expression: CallExpression, function_name: FName) -> Bytecode:
    """Emit delegate dispatch metadata for object or local storage."""
    script = Bytecode()
    match expression.callee:
        case IdentifierExpression(name=name):
            symbol = emitter.resolver.scope.resolve_variable(name)

            if ParameterModifier.OUT in symbol.declaration.modifiers:
                msg = "Direct invocation of out delegate parameters is not implemented yet"
                raise NotImplementedError(msg)

            local_storage = symbol.category is not VariableCategory.INSTANCE
            reference = emitter.variable_reference(name)

        case MemberExpression():
            property_member = emitter.resolver.resolve_member(expression.callee)
            local_storage = False
            reference = emitter.property_reference(property_member.owner_class, property_member.declaration)

        case _:
            msg = "Unsupported delegate-call target"
            raise NotImplementedError(msg)

    script += emitter.opcodes.DELEGATE_FUNCTION
    script += bytes((local_storage,))
    script += BytecodeReference(reference)
    script += BytecodeName(function_name)
    return script


def emit_call_body(emitter: FunctionEmitter, expression: CallExpression) -> Bytecode:
    """Emit function dispatch and arguments without an outer receiver context."""
    member = emitter.resolver.resolve_call(expression)
    function = member.declaration

    script = Bytecode()

    delegate = emitter.resolver.resolve_delegate_call(expression)
    if delegate is not None:
        script += _emit_delegate_call_header(emitter, expression, function.name)

    elif function.native_index is not None and function.native_index != 0:
        with script.native_function(function.native_index):
            for argument, parameter in zip(expression.arguments, function.parameters, strict=False):
                script += emit_call_argument(emitter, argument, parameter, member.owner_class)

        return script

    elif (
        isinstance(expression.callee, SuperExpression)
        or FunctionModifier.FINAL in function.modifiers
        or FunctionModifier.STATIC in function.modifiers
    ):
        owner = member.owner_class
        if member.state_name is not None:
            owner += member.state_name

        path = owner + function.name
        reference = emitter.builder.function_reference(path)

        script += emitter.opcodes.FINAL_FUNCTION
        script += BytecodeReference(reference)

    elif isinstance(expression.callee, GlobalExpression):
        script += emitter.opcodes.GLOBAL_FUNCTION
        script += BytecodeName(function.name)

    else:
        script += emitter.opcodes.VIRTUAL_FUNCTION
        script += BytecodeName(function.name)

    for argument, parameter in zip(expression.arguments, function.parameters, strict=False):
        script += emit_call_argument(emitter, argument, parameter, member.owner_class)

    for _ in function.parameters[len(expression.arguments) :]:
        script += emitter.opcodes.EMPTY_PARAMETER_VALUE

    script += emitter.opcodes.END_FUNCTION_PARAMS
    return script


def emit_call_expression(emitter: FunctionEmitter, expression: CallExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_call_expression."""
    builtin_call = emitter.resolver.resolve_builtin_call(expression)

    if builtin_call is not None:
        builtin, receiver = builtin_call
        return emit_builtin_call(emitter, expression, builtin, receiver)

    call = emit_call_body(emitter, expression)

    if not isinstance(expression.callee, MemberExpression):
        return call

    result_property = _references.call_return_property(emitter, expression)

    static_class = emitter.resolver.resolve_static_call_class(expression)

    if static_class is None:
        receiver_expression = expression.callee.object
        receiver = Bytecode()
        if emitter.resolver.type_of(receiver_expression).category is TypeCategory.INTERFACE:
            receiver += emitter.opcodes.INTERFACE_CONTEXT

        receiver += emitter.emit_expression(receiver_expression)

    else:
        receiver = Bytecode()
        receiver += emitter.opcodes.OBJECT_CONST
        receiver += BytecodeReference(emitter.builder.class_object_reference(static_class))

    script = Bytecode()
    with script.object_context(receiver, result_property, class_context=static_class is not None):
        script += call

    return script


def emit_builtin_call(
    emitter: FunctionEmitter, expression: CallExpression, builtin: BuiltinMember, receiver: Expression
) -> Bytecode:
    """Emit a built-in array operation and its arguments.

    Include operand bounds and delegate encoding where required.
    """
    opcodes = {
        BuiltinMember.ARRAY_ADD: emitter.opcodes.DYNAMIC_ARRAY_ADD,
        BuiltinMember.ARRAY_ADD_ITEM: emitter.opcodes.DYNAMIC_ARRAY_ADD_ITEM,
        BuiltinMember.ARRAY_INSERT: emitter.opcodes.DYNAMIC_ARRAY_INSERT,
        BuiltinMember.ARRAY_REMOVE: emitter.opcodes.DYNAMIC_ARRAY_REMOVE,
        BuiltinMember.ARRAY_INSERT_ITEM: emitter.opcodes.DYNAMIC_ARRAY_INSERT_ITEM,
        BuiltinMember.ARRAY_REMOVE_ITEM: emitter.opcodes.DYNAMIC_ARRAY_REMOVE_ITEM,
        BuiltinMember.ARRAY_FIND: emitter.opcodes.DYNAMIC_ARRAY_FIND,
        BuiltinMember.ARRAY_FIND_STRUCT: emitter.opcodes.DYNAMIC_ARRAY_FIND_STRUCT,
        BuiltinMember.ARRAY_SORT: emitter.opcodes.DYNAMIC_ARRAY_SORT,
    }
    signature = BUILTIN_CALL_SIGNATURES[builtin]
    arguments = require_builtin_arguments(expression, len(signature.arguments))

    script = Bytecode()
    script += opcodes[builtin]
    script += _variables.emit_array_operand(emitter, receiver)
    end: BytecodeLabel | None = None

    if builtin in (
        BuiltinMember.ARRAY_ADD_ITEM,
        BuiltinMember.ARRAY_INSERT_ITEM,
        BuiltinMember.ARRAY_REMOVE_ITEM,
        BuiltinMember.ARRAY_FIND,
        BuiltinMember.ARRAY_FIND_STRUCT,
        BuiltinMember.ARRAY_SORT,
    ):
        origin = BytecodeLabel()
        end = BytecodeLabel()
        script += BytecodeRelativeJump(origin, end)
        script += origin

    if builtin is BuiltinMember.ARRAY_SORT:
        comparator = emitter.resolver.resolve_array_sort_comparator(emitter.resolver.type_of(receiver), arguments[0])
        script += emitter.opcodes.INSTANCE_DELEGATE
        script += BytecodeName(comparator.declaration.name)
    else:
        for argument in arguments:
            script += emitter.emit_expression(argument)

    script += emitter.opcodes.END_FUNCTION_PARAMS

    if end is not None:
        script += end

    return script


def emit_call_argument(
    emitter: FunctionEmitter, argument: Expression | None, parameter: ParameterDeclaration, owner: ReferencePath
) -> Bytecode:
    """Emit an argument with omission, array, conversion, and out handling."""
    script = Bytecode()

    if argument is None:
        script += emitter.opcodes.EMPTY_PARAMETER_VALUE
        return script

    if emitter.resolver.array_dimension_of(argument) != 1:
        return _variables.emit_array_operand(emitter, argument)

    selector = emitter.resolver.parameter_cast_selector(argument, parameter, owner)
    operand = emitter.emit_expression(argument, modifying=ParameterModifier.OUT in parameter.modifiers)
    script.add_primitive_cast(operand, selector)
    return script
