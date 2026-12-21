import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from willow_package_builder.bytecode import Bytecode, BytecodeName, BytecodeReference, LoopBlock, SwitchBlock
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
from willow_package_builder.compiler.syntax.statements import (
    AssignmentStatement,
    BreakStatement,
    ContinueStatement,
    DoUntilStatement,
    EmptyStatement,
    ExpressionStatement,
    ForeachStatement,
    ForStatement,
    IfStatement,
    ReturnStatement,
    SwitchStatement,
    WhileStatement,
)
from willow_package_builder.games import get_game
from willow_package_builder.logging import error_context

from . import _calls, _control_flow, _delegates, _expressions, _operators, _references, _statements, _variables

if TYPE_CHECKING:
    from willow_package_builder.builder.classes.prepared_function import PreparedFunction
    from willow_package_builder.compiler.semantics.resolution import ExpressionResolver
    from willow_package_builder.compiler.syntax.declarations import VariableDeclaration
    from willow_package_builder.compiler.syntax.expressions import Expression
    from willow_package_builder.compiler.syntax.statements import Statement
    from willow_package_builder.opcode import Opcodes
    from willow_package_builder.upackage import FName, ReferencePath, UObject

    from ._emission_context import EmissionContext


@dataclass
class FunctionEmitter:
    """Emit UnrealScript function bytecode using resolved types and declarations.

    Provide the shared API for expression and statement emission while owning
    the current function, opcode set, and control-flow targets.
    """

    resolver: ExpressionResolver
    builder: EmissionContext
    function_object: UObject

    _loops: list[LoopBlock] = field(default_factory=list, init=False, repr=False)
    _opcodes: Opcodes = field(default_factory=lambda: get_game().OPCODES, init=False, repr=False)
    _break_targets: list[LoopBlock | SwitchBlock] = field(default_factory=list, init=False, repr=False)

    @property
    def opcodes(self) -> Opcodes:
        """Return the opcode set selected for the current target game."""
        return self._opcodes

    def emit_expression(self, expression: Expression, *, modifying: bool = False) -> Bytecode:  # noqa: C901, PLR0911, PLR0912
        """Convert an expression into bytecode."""
        match expression:
            case BooleanExpression() | IntegerExpression() | FloatExpression() | StringExpression():
                script = Bytecode()
                script.add_constant(expression.value)
                return script

            case IdentifierExpression():
                return self._emit_identifier_expression(expression, modifying=modifying)

            case BinaryExpression():
                return self._emit_binary_expression(expression)

            case UnaryExpression():
                return self._emit_unary_expression(expression)

            case CastExpression():
                return self._emit_cast_expression(expression)

            case CallExpression():
                return self._emit_call_expression(expression)

            case DefaultPropertyExpression():
                return self._emit_default_property_expression(expression)

            case MemberExpression():
                return self._emit_member_expression(expression, modifying=modifying)

            case SelfExpression():
                return Bytecode() + self._opcodes.SELF

            case NoneExpression():
                return Bytecode() + self._opcodes.NO_OBJECT

            case ClassLiteralExpression(path=path):
                target = self.resolver.resolve_class_literal(path)
                script = Bytecode()
                script += self._opcodes.OBJECT_CONST
                script += BytecodeReference(self.builder.class_object_reference(target))
                return script

            case NewExpression():
                return self._emit_new_expression(expression)

            case IndexExpression():
                return self._emit_index_expression(expression)

            case NameExpression():
                return Bytecode() + self._opcodes.NAME_CONST + BytecodeName(expression.value)

            case ArrayCountExpression():
                script = Bytecode()
                script.add_constant(self.resolver.resolve_array_count(expression))
                return script

            case EnumMemberExpression(ordinal=ordinal):
                return Bytecode() + self._opcodes.BYTE_CONST + bytes((ordinal,))

            case ConditionalExpression():
                return self._emit_conditional_expression(expression)

            case VectorExpression(x=x, y=y, z=z):
                return Bytecode() + self._opcodes.VECTOR_CONST + struct.pack("<fff", x, y, z)

            case FunctionReferenceExpression():
                return _delegates.emit_function_reference(self, expression)

            case EmptyDelegateExpression():
                return Bytecode() + self._opcodes.EMPTY_DELEGATE

            case DelegateComparisonExpression():
                return _delegates.emit_delegate_comparison(self, expression)

            case _:
                msg = f"Unsupported expression type: {type(expression).__name__}"
                raise NotImplementedError(msg)

    def _emit_statement(self, statement: Statement) -> Bytecode:
        """Dispatch a basic statement or delegate control-flow emission."""
        match statement:
            case EmptyStatement():
                return Bytecode()

            case AssignmentStatement():
                return self._emit_assignment_statement(statement)

            case ReturnStatement():
                return self._emit_return_statement(statement)

            case ExpressionStatement():
                return self._emit_expression_statement(statement)

            case _:
                return self._emit__control_flow_statement(statement)

    def _emit__control_flow_statement(self, statement: Statement) -> Bytecode:
        """Dispatch a branch, loop, or control-transfer statement."""
        match statement:
            case SwitchStatement():
                script = self._emit_switch_statement(statement)

            case IfStatement():
                script = self._emit_if_statement(statement)

            case WhileStatement():
                script = self._emit_while_statement(statement)

            case BreakStatement():
                script = self._emit_break_statement()

            case ContinueStatement():
                script = self._emit_continue_statement()

            case ForStatement():
                script = self._emit_for_statement(statement)

            case DoUntilStatement():
                script = self._emit_do_until_statement(statement)

            case ForeachStatement():
                script = self._emit_foreach_statement(statement)

            case _:
                msg = f"Unsupported statement type: {type(statement).__name__}"
                raise TypeError(msg)

        return script

    def emit_statement(self, statement: Statement) -> Bytecode:
        """Emit a statement while attaching its source location to any errors."""
        scope = self.resolver.scope
        source = self.resolver.context.loader.source_path(scope.class_path)

        with error_context(source=source, location=statement.location):
            return self._emit_statement(statement)

    def property_reference(
        self,
        owner_class: ReferencePath,
        declaration: VariableDeclaration,
        *,
        declaring_struct: ReferencePath | None = None,
    ) -> ReferencePath:
        """Resolve a class or struct property to a package object reference.

        Use an existing export for properties in the current package, otherwise
        ensure an import with the property's resolved class.
        """
        return _references.property_reference(self, owner_class, declaration, declaring_struct=declaring_struct)

    def variable_reference(self, name: FName) -> ReferencePath:
        """Resolve a scoped variable to its property object reference.

        Find local and parameter exports on the current function, or resolve
        instance properties through their declaring class.
        """
        return _references.variable_reference(self, name)

    def _emit_binary_expression(self, expression: BinaryExpression) -> Bytecode:
        """Emit a binary operator call with operand conversions.

        Preserve short-circuit evaluation and support interface comparison calls.
        """
        return _operators.emit_binary_expression(self, expression)

    def _emit_unary_expression(self, expression: UnaryExpression) -> Bytecode:
        """Emit a native unary operator call with its operand conversion."""
        return _operators.emit_unary_expression(self, expression)

    def _emit_cast_expression(self, expression: CastExpression) -> Bytecode:
        """Emit a primitive, object, or interface cast and its operand."""
        return _expressions.emit_cast_expression(self, expression)

    def _emit_new_expression(self, expression: NewExpression) -> Bytecode:
        """Emit object construction operands, preserving omitted argument slots."""
        return _expressions.emit_new_expression(self, expression)

    def _emit_conditional_expression(self, expression: ConditionalExpression) -> Bytecode:
        """Emit a conditional expression with offsets delimiting each branch."""
        return _expressions.emit_conditional_expression(self, expression)

    def _emit_identifier_expression(
        self, expression: IdentifierExpression, *, array_operand: bool = False, modifying: bool = False
    ) -> Bytecode:
        """Emit a scoped variable read or writable reference.

        Preserve fixed-array storage when array_operand is set, and suppress
        declared-delegate fallback when modifying the variable.
        """
        return _variables.emit_identifier_expression(self, expression, array_operand=array_operand, modifying=modifying)

    def _emit_default_property_expression(
        self, expression: DefaultPropertyExpression, *, array_operand: bool = False
    ) -> Bytecode:
        """Emit default-property access on the current or supplied class.

        Preserve fixed-array storage when array_operand is set.
        """
        return _variables.emit_default_property_expression(self, expression, array_operand=array_operand)

    def _emit_member_expression(
        self, expression: MemberExpression, *, array_operand: bool = False, modifying: bool = False
    ) -> Bytecode:
        """Emit object or struct member access, including dynamic-array length.

        Preserve array storage and writable struct access when requested.
        """
        return _variables.emit_member_expression(self, expression, array_operand=array_operand, modifying=modifying)

    def _emit_index_expression(self, expression: IndexExpression) -> Bytecode:
        """Emit fixed or dynamic array element access with index conversion."""
        return _variables.emit_index_expression(self, expression)

    def _emit_call_expression(self, expression: CallExpression) -> Bytecode:
        """Emit function dispatch, arguments, and any receiver context.

        Handle built-in, delegate, native, static, global, and virtual calls.
        """
        return _calls.emit_call_expression(self, expression)

    def _emit_assignment_statement(self, statement: AssignmentStatement) -> Bytecode:
        """Emit an assignment with the target's storage and conversion semantics.

        Handle attributes, interfaces, dynamic arrays, booleans, and delegates.
        """
        return _statements.emit_assignment_statement(self, statement)

    def _emit_expression_statement(self, statement: ExpressionStatement) -> Bytecode:
        """Emit an expression whose result is discarded.

        Include return-value cleanup for supported string, array, and Sort
        expressions.
        """
        return _statements.emit_expression_statement(self, statement)

    def _emit_return_statement(self, statement: ReturnStatement) -> Bytecode:
        """Emit a return value and unwind any active iterator loops.

        Apply the return type's permitted conversion, or emit an empty value
        for a return without an expression.
        """
        return _statements.emit_return_statement(self, statement, self._loops)

    def _emit_if_statement(self, statement: IfStatement) -> Bytecode:
        """Emit conditional branches with an optional else block."""
        return _control_flow.emit_if_statement(self, statement)

    def _emit_while_statement(self, statement: WhileStatement) -> Bytecode:
        """Emit a while loop with scoped break and continue targets."""
        return _control_flow.emit_while_statement(self, statement, self._loops, self._break_targets)

    def _emit_break_statement(self) -> Bytecode:
        """Emit a jump out of the innermost loop or switch."""
        return _control_flow.emit_break_statement(self._break_targets)

    def _emit_continue_statement(self) -> Bytecode:
        """Emit a jump to the innermost loop's continue target."""
        return _control_flow.emit_continue_statement(self._loops)

    def _emit_for_statement(self, statement: ForStatement) -> Bytecode:
        """Emit a for loop with initialization, condition, and increment."""
        return _control_flow.emit_for_statement(self, statement, self._loops, self._break_targets)

    def _emit_do_until_statement(self, statement: DoUntilStatement) -> Bytecode:
        """Emit a loop that tests its termination condition after the body."""
        return _control_flow.emit_do_until_statement(self, statement, self._loops, self._break_targets)

    def _emit_switch_statement(self, statement: SwitchStatement) -> Bytecode:
        """Emit switch cases with a scoped break target and case-value conversions."""
        return _control_flow.emit_switch_statement(self, statement, self._break_targets)

    def _emit_foreach_statement(self, statement: ForeachStatement) -> Bytecode:
        """Emit dynamic-array or native iterator traversal.

        Preserve receiver context and register iterator break, continue, and
        return-cleanup targets while emitting the body.
        """
        return _control_flow.emit_foreach_statement(self, statement, self._loops, self._break_targets)

    def emit_body(self, function: PreparedFunction) -> Bytecode:
        """Validate and emit a prepared function's complete script bytecode.

        Emit optional parameter defaults, require returns on all supported
        non-void paths, and append the script terminator.
        """
        return _statements.emit_body(self, function)
