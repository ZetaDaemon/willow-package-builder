from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeReference
from willow_package_builder.compiler.semantics.builtin_members import BuiltinMember
from willow_package_builder.compiler.semantics.delegates import is_delegate_storage
from willow_package_builder.compiler.semantics.scope import VariableCategory
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import (
    DefaultPropertyExpression,
    IdentifierExpression,
    MemberExpression,
)
from willow_package_builder.compiler.syntax.modifiers import ParameterModifier, VariableModifier
from willow_package_builder.games import get_game
from willow_package_builder.logging import CompilationError

from . import _delegates

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.expressions import Expression, IndexExpression

    from ._emitter import FunctionEmitter


def emit_identifier_expression(
    emitter: FunctionEmitter, expression: IdentifierExpression, *, array_operand: bool = False, modifying: bool = False
) -> Bytecode:
    """Implement FunctionEmitter._emit_identifier_expression."""
    symbol = emitter.resolver.scope.resolve_variable(expression.name)

    resolved = emitter.resolver.resolve_declared_type(symbol.declaration.type_ref, symbol.owner_class)
    if not array_operand and resolved.category not in (
        TypeCategory.INT,
        TypeCategory.BOOL,
        TypeCategory.FLOAT,
        TypeCategory.STRING,
        TypeCategory.OBJECT,
        TypeCategory.CLASS,
        TypeCategory.BYTE,
        TypeCategory.ENUM,
        TypeCategory.NAME,
        TypeCategory.ARRAY,
        TypeCategory.BYTE,
        TypeCategory.STRUCT,
        TypeCategory.INTERFACE,
        TypeCategory.DELEGATE,
    ):
        msg = f"Variable bytecode for type {resolved} is not supported yet"
        raise NotImplementedError(msg)

    if not array_operand and symbol.declaration.array_dimension != 1:
        msg = f"Fixed array {expression.name!r} requires an element index"
        raise CompilationError(msg)

    script = Bytecode()

    if not array_operand and resolved.category is TypeCategory.BOOL:
        script += emitter.opcodes.BOOL_VARIABLE

    reference = emitter.variable_reference(expression.name)
    signature = resolved.declaration_path
    if (
        not modifying
        and symbol.category is VariableCategory.INSTANCE
        and resolved.category is TypeCategory.DELEGATE
        and signature is not None
        and is_delegate_storage(symbol.declaration.name, symbol.owner_class, signature)
    ):
        return _delegates.emit_declared_delegate_read(emitter, reference, signature)

    if VariableModifier.ATTRIBUTE in symbol.declaration.modifiers:
        script += emitter.opcodes.ATTRIBUTE_VARIABLE
        script += BytecodeReference(reference)
    elif symbol.category is VariableCategory.INSTANCE:
        script.add_instance_variable(reference)
    elif ParameterModifier.OUT in symbol.declaration.modifiers:
        script += emitter.opcodes.OUT_VARIABLE
        script += BytecodeReference(reference)
    else:
        script.add_local_variable(reference)

    return script


def emit_default_property_expression(
    emitter: FunctionEmitter, expression: DefaultPropertyExpression, *, array_operand: bool = False
) -> Bytecode:
    """Implement FunctionEmitter._emit_default_property_expression."""
    member = emitter.resolver.resolve_default_property(expression)
    declaration = member.declaration
    resolved = emitter.resolver.resolve_declared_type(declaration.type_ref, member.owner_class)

    if not array_operand and declaration.array_dimension != 1:
        msg = f"Fixed array {expression.name!r} requires an element index"
        raise CompilationError(msg)

    reference = emitter.property_reference(member.owner_class, declaration)

    value = Bytecode()
    if not array_operand and resolved.category is TypeCategory.BOOL:
        value += emitter.opcodes.BOOL_VARIABLE

    value += emitter.opcodes.DEFAULT_VARIABLE
    value += BytecodeReference(reference)

    if expression.class_expression is None:
        return value

    receiver = emitter.emit_expression(expression.class_expression)
    script = Bytecode()
    with script.object_context(receiver, reference, class_context=True):
        script += value

    return script


def emit_member_expression(
    emitter: FunctionEmitter, expression: MemberExpression, *, array_operand: bool = False, modifying: bool = False
) -> Bytecode:
    """Implement FunctionEmitter._emit_member_expression."""
    if emitter.resolver.resolve_builtin_member(expression) is BuiltinMember.ARRAY_LENGTH:
        script = Bytecode()
        script += emitter.opcodes.DYNAMIC_ARRAY_LENGTH
        script += emit_array_operand(emitter, expression.object)
        return script

    member = emitter.resolver.resolve_member(expression)
    declaration = member.declaration
    resolved = emitter.resolver.resolve_declared_type(declaration.type_ref, member.owner_class)

    if not array_operand and declaration.array_dimension != 1:
        msg = f"Fixed array {expression.name!r} requires an element index"
        raise CompilationError(msg)

    if not array_operand and resolved.category not in (
        TypeCategory.INT,
        TypeCategory.BOOL,
        TypeCategory.FLOAT,
        TypeCategory.STRING,
        TypeCategory.OBJECT,
        TypeCategory.CLASS,
        TypeCategory.BYTE,
        TypeCategory.NAME,
        TypeCategory.ARRAY,
        TypeCategory.ENUM,
        TypeCategory.STRUCT,
        TypeCategory.INTERFACE,
        TypeCategory.DELEGATE,
    ):
        msg = f"Member bytecode for type {resolved} is not implemented yet"
        raise NotImplementedError(msg)

    receiver_type = emitter.resolver.type_of(expression.object)
    if receiver_type.category is TypeCategory.STRUCT:
        struct_path = receiver_type.declaration_path
        if struct_path is None:
            msg = "Struct type has no declaration path"
            raise ValueError(msg)

        context = emitter.builder.context
        hierarchy = context.references.struct_hierarchy(struct_path, context.parents, context.packages)
        declaring_struct = next(
            owner + struct.name
            for owner, struct in reversed(hierarchy)
            if any(field is declaration for field in struct.variables)
        )
        reference = emitter.property_reference(member.owner_class, declaration, declaring_struct=declaring_struct)

        script = Bytecode()
        script += emitter.opcodes.STRUCT_MEMBER
        script += BytecodeReference(reference)
        script += BytecodeReference(emitter.builder.struct_reference(struct_path))
        # Read directly from the struct's storage without marking it modified.
        script += bytes((0, modifying))
        script += emitter.emit_expression(expression.object, modifying=modifying)
        return script

    reference = emitter.property_reference(member.owner_class, declaration)
    receiver = emitter.emit_expression(expression.object)

    script = Bytecode()
    with script.object_context(receiver, reference):
        if not array_operand and resolved.category is TypeCategory.BOOL:
            script += emitter.opcodes.BOOL_VARIABLE

        signature = resolved.declaration_path
        if (
            not modifying
            and resolved.category is TypeCategory.DELEGATE
            and signature is not None
            and is_delegate_storage(declaration.name, member.owner_class, signature)
        ):
            script += _delegates.emit_declared_delegate_read(emitter, reference, signature)
        elif VariableModifier.ATTRIBUTE in declaration.modifiers:
            script += emitter.opcodes.ATTRIBUTE_VARIABLE
            script += BytecodeReference(reference)
        else:
            script.add_instance_variable(reference)

    return script


def emit_array_operand(emitter: FunctionEmitter, expression: Expression) -> Bytecode:
    """Emit array storage referenced by a variable, member, or default property."""
    match expression:
        case IdentifierExpression():
            return emit_identifier_expression(emitter, expression, array_operand=True)

        case MemberExpression():
            return emit_member_expression(emitter, expression, array_operand=True)

        case DefaultPropertyExpression():
            return emit_default_property_expression(emitter, expression, array_operand=True)

        case _:
            msg = "Array operations currently require an array variable or member"
            raise NotImplementedError(msg)


def emit_index_expression(emitter: FunctionEmitter, expression: IndexExpression) -> Bytecode:
    """Implement FunctionEmitter._emit_index_expression."""
    element = emitter.resolver.type_of(expression)
    if element.category not in (
        TypeCategory.INT,
        TypeCategory.FLOAT,
        TypeCategory.STRING,
        TypeCategory.OBJECT,
        TypeCategory.CLASS,
        TypeCategory.BYTE,
        TypeCategory.NAME,
        TypeCategory.STRUCT,
        TypeCategory.ENUM,
        TypeCategory.BOOL,
        TypeCategory.DELEGATE,
    ):
        msg = f"Indexed access to {element.category} arrays is not implemented yet"
        raise NotImplementedError(msg)

    array = emit_array_operand(emitter, expression.array)

    script = Bytecode()
    if emitter.resolver.array_dimension_of(expression.array) != 1:
        script += emitter.opcodes.ARRAY_ELEMENT
    else:
        script += emitter.opcodes.DYNAMIC_ARRAY_ELEMENT

    enum_index = emitter.resolver.resolve_enum_index(expression)
    if enum_index is None:
        index_type = emitter.resolver.type_of(expression.index)
        selector = None
        if index_type.category in (TypeCategory.BYTE, TypeCategory.ENUM):
            selector = get_game().PRIMITIVE_CAST_SELECTORS.BYTE_TO_INT
        script.add_primitive_cast(emitter.emit_expression(expression.index), selector)
    else:
        script.add_constant(enum_index)

    script += array
    return script
