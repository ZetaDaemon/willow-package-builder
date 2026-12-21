import struct
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import IntEnum
from typing import TYPE_CHECKING, ClassVar, Self, override

from willow_package_builder.games import get_game

from .opcode import Opcode, Opcodes

if TYPE_CHECKING:
    from collections.abc import Generator

    from willow_package_builder.upackage import FName

    from .upackage import Package, ReferencePath


FIRST_EXTENDED_NATIVE = 0x60
LAST_EXTENDED_NATIVE = 0x6F

MIN_NATIVE_INDEX = 1
MAX_NATIVE_INDEX = 0x0FFF

FIRST_DIRECT_NATIVE = 0x70
LAST_DIRECT_NATIVE = 0xFF

UINT16_MAX = (1 << 16) - 1


class PropertyType(IntEnum):
    """Native property type codes used without a property reference."""

    NONE = 0
    DELEGATE = 7


class BytecodeItem(ABC):
    """ABC for bytecode items.

    Memory size can differ from the length of the raw bytecode.
    """

    _MEMORY_SIZE: ClassVar[int]

    def memory_size(self) -> int:
        """Get the memory size."""
        return self._MEMORY_SIZE

    @abstractmethod
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        """Serialize this item into package bytecode."""


@dataclass(frozen=True, eq=False)
class BytecodeLabel(BytecodeItem):
    """A position in the instruction stream."""

    _MEMORY_SIZE: ClassVar[int] = 0

    @override
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        return b""


@dataclass(frozen=True)
class BytecodeJump(BytecodeItem):
    """An absolute VM offset, resolved during serialization."""

    target: BytecodeLabel

    _MEMORY_SIZE: ClassVar[int] = 2

    @override
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        offset = bytecode.get_label_offset(self.target)

        if not 0 <= offset <= UINT16_MAX:
            msg = f"Jump target outside of it's encoding range: {offset}"
            raise ValueError(msg)

        return struct.pack("<H", offset)


@dataclass(frozen=True)
class BytecodeReference(BytecodeItem):
    """An object reference within bytecode."""

    reference: ReferencePath

    _MEMORY_SIZE: ClassVar[int] = 8

    @override
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        return self.reference.serialize(package)


@dataclass(frozen=True)
class BytecodeRelativeJump(BytecodeItem):
    origin: BytecodeLabel
    target: BytecodeLabel

    _MEMORY_SIZE: ClassVar[int] = 2

    @override
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        offset = bytecode.get_label_offset(self.target) - bytecode.get_label_offset(self.origin)

        if not 0 <= offset <= UINT16_MAX:
            msg = f"Relative jump distance outside encoding range: {offset}"
            raise ValueError(msg)

        return struct.pack("<H", offset)


@dataclass(frozen=True)
class BytecodeName(BytecodeItem):
    name: FName

    _MEMORY_SIZE: ClassVar[int] = 8

    @override
    def serialize(self, package: Package, bytecode: Bytecode) -> bytes:
        return self.name.serialize(package)


@dataclass
class IfBlock:
    bytecode: Bytecode
    otherwise: BytecodeLabel | None
    end: BytecodeLabel = field(default_factory=BytecodeLabel)
    active: bool = True

    _opcodes: Opcodes = field(default_factory=lambda: get_game().OPCODES, init=False, repr=False)

    def _advance_branch(self) -> None:
        """Close the preceding body and place its false-condition label."""
        if not self.active:
            msg = "Branch must be inside its if context"
            raise ValueError(msg)

        if self.otherwise is None:
            msg = "Cannot add a branch after else"
            raise ValueError(msg)

        self.bytecode += self._opcodes.JUMP
        self.bytecode += BytecodeJump(self.end)
        self.bytecode += self.otherwise

    @contextmanager
    def elif_statement(self, condition: Bytecode) -> Generator[None]:
        self._advance_branch()
        self.otherwise = self.bytecode.begin_if(condition)
        yield

    @contextmanager
    def else_statement(self) -> Generator[None]:
        self._advance_branch()
        self.otherwise = None
        yield


@dataclass
class SwitchBlock:
    bytecode: Bytecode
    end: BytecodeLabel = field(default_factory=BytecodeLabel)
    next_case: BytecodeLabel | None = None
    has_default: bool = False
    active: bool = True

    _opcodes: Opcodes = field(default_factory=lambda: get_game().OPCODES, init=False, repr=False)

    @contextmanager
    def case_statement(self, value: Bytecode | None) -> Generator[None]:
        if not self.active:
            msg = "Case must be inside its switch context"
            raise RuntimeError(msg)

        if self.has_default:
            msg = "Cannot add a case after default"
            raise ValueError(msg)

        if self.next_case is not None:
            self.bytecode += self.next_case

        self.bytecode += self._opcodes.CASE

        if value is None:
            self.has_default = True
            self.next_case = None
            self.bytecode += struct.pack("<H", UINT16_MAX)
        else:
            self.next_case = BytecodeLabel()
            self.bytecode += BytecodeJump(self.next_case)
            self.bytecode += value

        yield

    def break_statement(self) -> Bytecode:
        if not self.active:
            msg = "Switch block is no longer active"
            raise RuntimeError(msg)

        script = Bytecode()
        script += self._opcodes.JUMP
        script += BytecodeJump(self.end)
        return script


@dataclass
class LoopBlock:
    bytecode: Bytecode
    continue_target: BytecodeLabel
    break_target: BytecodeLabel
    active: bool = True
    iterator: bool = field(default=False, kw_only=True)

    _opcodes: Opcodes = field(default_factory=lambda: get_game().OPCODES, init=False, repr=False)

    def break_statement(self) -> Bytecode:
        if not self.active:
            msg = "Loop block is no longer active"
            raise RuntimeError(msg)

        script = Bytecode()
        script += self._opcodes.JUMP
        script += BytecodeJump(self.break_target)
        return script

    def continue_statement(self) -> Bytecode:
        if not self.active:
            msg = "Loop block is no longer active"
            raise RuntimeError(msg)

        script = Bytecode()
        script += self._opcodes.JUMP
        script += BytecodeJump(self.continue_target)
        return script


@dataclass
class Bytecode:
    parts: list[bytes | BytecodeItem] = field(default_factory=list)

    _label_offsets: dict[BytecodeLabel, int] = field(default_factory=dict, init=False, repr=False)

    _opcodes: Opcodes = field(default_factory=lambda: get_game().OPCODES, init=False, repr=False)

    def __iadd__(self, other: Bytecode | bytes | BytecodeItem | Opcode) -> Self:
        match other:
            case Bytecode():
                self.parts.extend(other.parts)

            case Opcode():
                self.parts.append(struct.pack("<B", other))

            case bytes() | BytecodeItem():
                self.parts.append(other)

            case _:
                return NotImplemented

        return self

    def __add__(self, other: Bytecode | bytes | BytecodeItem | Opcode) -> Bytecode:
        result = Bytecode(self.parts.copy())
        result += other
        return result

    def add_primitive_cast(self, operand: Bytecode, selector: Opcode | None) -> None:
        """Append an operand with an optional primitive conversion."""
        if selector is not None:
            self += self._opcodes.PRIMITIVE_CAST
            self += selector

        self += operand

    def add_constant(self, value: bool | float | str) -> None:
        match value:
            case bool():
                self += self._opcodes.TRUE if value else self._opcodes.FALSE

            case int():
                match value:
                    case 0:
                        self += self._opcodes.INT_ZERO
                    case 1:
                        self += self._opcodes.INT_ONE
                    case _:
                        self += self._opcodes.INT_CONST
                        self += struct.pack("<i", value)

            case float():
                self += self._opcodes.FLOAT_CONST
                self += struct.pack("<f", value)

            case str():
                if "\0" in value:
                    msg = "Bytecode string constants cannot contain embedded null characters"
                    raise ValueError(msg)

                try:
                    encoded = value.encode("ascii") + b"\0"
                    opcode = self._opcodes.STRING_CONST
                except UnicodeEncodeError:
                    encoded = value.encode("utf-16-le") + b"\0\0"
                    opcode = self._opcodes.UNICODE_STRING_CONST

                self += opcode
                self += encoded

    def memory_size(self) -> int:
        return sum(
            len(part) if isinstance(part, bytes) else part.memory_size() for part in self.parts
        )

    def calculate_label_offsets(self) -> None:
        self._label_offsets.clear()
        offset = 0

        for part in self.parts:
            if isinstance(part, BytecodeLabel):
                if part in self._label_offsets:
                    msg = "Bytecode label was placed more than once"
                    raise ValueError(msg)

                self._label_offsets[part] = offset

            offset += len(part) if isinstance(part, bytes) else part.memory_size()

    def get_label_offset(self, label: BytecodeLabel) -> int:
        """Get the offset for a label."""
        offset = self._label_offsets.get(label)
        if offset is None:
            msg = "Jump target was never placed"
            raise ValueError(msg) from None
        return offset

    def serialize(self, package: Package) -> bytes:
        self.calculate_label_offsets()

        return b"".join(
            part if isinstance(part, bytes) else part.serialize(package, self)
            for part in self.parts
        )

    def add_local_variable(self, reference: ReferencePath) -> None:
        self += self._opcodes.LOCAL_VARIABLE
        self += BytecodeReference(reference)

    def add_instance_variable(self, reference: ReferencePath) -> None:
        self += self._opcodes.INSTANCE_VARIABLE
        self += BytecodeReference(reference)

    def begin_native_call(self, native_index: int) -> None:
        if not MIN_NATIVE_INDEX <= native_index <= MAX_NATIVE_INDEX:
            msg = (
                f"Native index {native_index} is outside the supported "
                f"format range {MIN_NATIVE_INDEX}-{MAX_NATIVE_INDEX}"
            )
            raise ValueError(msg)

        if FIRST_DIRECT_NATIVE <= native_index <= LAST_DIRECT_NATIVE:
            self += struct.pack("<B", native_index)
        else:
            high, low = native_index.to_bytes(2, "big")
            self += struct.pack("<BB", FIRST_EXTENDED_NATIVE + high, low)

    def end_native_call(self) -> None:
        self += self._opcodes.END_FUNCTION_PARAMS

    @contextmanager
    def native_function(self, native_index: int) -> Generator[None]:
        self.begin_native_call(native_index)

        try:
            yield
        finally:
            self.end_native_call()

    def begin_if(self, condition: Bytecode) -> BytecodeLabel:
        end = BytecodeLabel()
        self += self._opcodes.JUMP_IF_NOT
        self += BytecodeJump(end)
        self += condition
        return end

    @contextmanager
    def if_statement(self, condition: Bytecode) -> Generator[IfBlock]:
        branch = IfBlock(self, self.begin_if(condition))

        try:
            yield branch
        finally:
            branch.active = False

        if branch.otherwise is not None:
            self += branch.otherwise

        self += branch.end

    @contextmanager
    def switch_statement(self, expression: Bytecode, value_size: int) -> Generator[SwitchBlock]:
        block = SwitchBlock(self)

        self += self._opcodes.SWITCH_SIZE
        self += expression
        self += struct.pack("<I", value_size)

        try:
            yield block
        finally:
            block.active = False

        if block.next_case is not None:
            self += block.next_case

        if not block.has_default:
            self += self._opcodes.CASE
            self += struct.pack("<H", UINT16_MAX)

        self += block.end

    @contextmanager
    def while_statement(self, condition: Bytecode) -> Generator[LoopBlock]:
        start = BytecodeLabel()
        end = BytecodeLabel()
        loop = LoopBlock(self, start, end)

        self += start
        self += self._opcodes.JUMP_IF_NOT
        self += BytecodeJump(end)
        self += condition

        try:
            yield loop
        finally:
            loop.active = False

        self += self._opcodes.JUMP
        self += BytecodeJump(start)
        self += end

    @contextmanager
    def array_foreach(
        self, array: Bytecode, item: Bytecode, index: Bytecode | None
    ) -> Generator[LoopBlock]:
        """Emit a dynamic array iterator and its loop exit."""
        advance = BytecodeLabel()
        cleanup = BytecodeLabel()
        loop = LoopBlock(self, advance, cleanup, iterator=True)

        self += self._opcodes.DYNAMIC_ARRAY_ITERATOR
        self += array
        self += item
        self += bytes((int(index is not None),))

        if index is None:
            self += self._opcodes.EMPTY_PARAMETER_VALUE
        else:
            self += index

        self += BytecodeJump(cleanup)

        try:
            yield loop
        finally:
            loop.active = False

        self += advance
        self += self._opcodes.ITERATOR_NEXT
        self += cleanup
        self += self._opcodes.ITERATOR_POP

    @contextmanager
    def native_foreach(self, call: Bytecode, *, skip: BytecodeLabel) -> Generator[LoopBlock]:
        """Emit a native iterator and its loop exit."""
        advance = BytecodeLabel()
        cleanup = BytecodeLabel()
        loop = LoopBlock(self, advance, cleanup, iterator=True)

        self += self._opcodes.ITERATOR
        self += call
        self += BytecodeJump(cleanup)

        try:
            yield loop
        finally:
            loop.active = False

        self += advance
        self += self._opcodes.ITERATOR_NEXT
        self += cleanup
        self += self._opcodes.ITERATOR_POP
        self += skip

    @contextmanager
    def for_statement(
        self, initializer: Bytecode, condition: Bytecode, increment: Bytecode
    ) -> Generator[LoopBlock]:
        condition_label = BytecodeLabel()
        increment_label = BytecodeLabel()
        end = BytecodeLabel()
        loop = LoopBlock(self, increment_label, end)

        self += initializer

        self += condition_label
        self += self._opcodes.JUMP_IF_NOT
        self += BytecodeJump(end)
        self += condition

        try:
            yield loop
        finally:
            loop.active = False

        self += increment_label
        self += increment

        self += self._opcodes.JUMP
        self += BytecodeJump(condition_label)
        self += end

    @contextmanager
    def do_until_statement(self, condition: Bytecode) -> Generator[LoopBlock]:
        start = BytecodeLabel()
        condition_label = BytecodeLabel()
        end = BytecodeLabel()
        loop = LoopBlock(self, condition_label, end)

        self += start

        try:
            yield loop
        finally:
            loop.active = False

        self += condition_label
        self += self._opcodes.JUMP_IF_NOT
        self += BytecodeJump(start)
        self += condition
        self += end

    @contextmanager
    def default_parameter(self) -> Generator[None]:
        origin = BytecodeLabel()
        end = BytecodeLabel()

        self += self._opcodes.DEFAULT_PARAMETER_VALUE
        self += BytecodeRelativeJump(origin, end)
        self += origin

        yield

        self += self._opcodes.END_PARAMETER_VALUE
        self += end

    @contextmanager
    def object_context(
        self,
        receiver: Bytecode,
        result_property: ReferencePath,
        *,
        class_context: bool = False,
        skip: BytecodeLabel | None = None,
        null_property_type: PropertyType = PropertyType.NONE,
    ) -> Generator[None]:
        origin = BytecodeLabel()
        end = BytecodeLabel() if skip is None else skip

        self += self._opcodes.CLASS_CONTEXT if class_context else self._opcodes.CONTEXT
        self += receiver
        self += BytecodeRelativeJump(origin, end)
        self += BytecodeReference(result_property)
        self += struct.pack("<B", null_property_type)
        self += origin

        yield

        if skip is None:
            self += end
