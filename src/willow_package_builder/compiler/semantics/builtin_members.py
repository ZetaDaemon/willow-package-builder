from dataclasses import dataclass, field
from enum import Enum, auto

from willow_package_builder.upackage import FName

from .types import TypeCategory


class BuiltinMember(Enum):
    ARRAY_LENGTH = auto()
    ARRAY_ADD = auto()
    ARRAY_ADD_ITEM = auto()
    ARRAY_INSERT = auto()
    ARRAY_REMOVE = auto()
    ARRAY_INSERT_ITEM = auto()
    ARRAY_REMOVE_ITEM = auto()
    ARRAY_FIND = auto()
    ARRAY_FIND_STRUCT = auto()
    ARRAY_SORT = auto()


BUILTIN_MEMBERS = {
    (TypeCategory.ARRAY, FName("Length")): BuiltinMember.ARRAY_LENGTH,
    (TypeCategory.ARRAY, FName("Add")): BuiltinMember.ARRAY_ADD,
    (TypeCategory.ARRAY, FName("AddItem")): BuiltinMember.ARRAY_ADD_ITEM,
    (TypeCategory.ARRAY, FName("Insert")): BuiltinMember.ARRAY_INSERT,
    (TypeCategory.ARRAY, FName("Remove")): BuiltinMember.ARRAY_REMOVE,
    (TypeCategory.ARRAY, FName("InsertItem")): BuiltinMember.ARRAY_INSERT_ITEM,
    (TypeCategory.ARRAY, FName("RemoveItem")): BuiltinMember.ARRAY_REMOVE_ITEM,
    (TypeCategory.ARRAY, FName("Find")): BuiltinMember.ARRAY_FIND,
    (TypeCategory.ARRAY, FName("Sort")): BuiltinMember.ARRAY_SORT,
}


@dataclass(frozen=True)
class BuiltinCallSignature:
    """A call signature; None in the arguments denotes the array element type."""

    result: TypeCategory | None
    arguments: tuple[TypeCategory | None, ...]
    mutates_receiver: bool = field(default=True, kw_only=True)


BUILTIN_CALL_SIGNATURES = {
    BuiltinMember.ARRAY_ADD: BuiltinCallSignature(TypeCategory.INT, (TypeCategory.INT,)),
    BuiltinMember.ARRAY_ADD_ITEM: BuiltinCallSignature(TypeCategory.INT, (None,)),
    BuiltinMember.ARRAY_INSERT: BuiltinCallSignature(TypeCategory.VOID, (TypeCategory.INT, TypeCategory.INT)),
    BuiltinMember.ARRAY_REMOVE: BuiltinCallSignature(TypeCategory.VOID, (TypeCategory.INT, TypeCategory.INT)),
    BuiltinMember.ARRAY_INSERT_ITEM: BuiltinCallSignature(TypeCategory.INT, (TypeCategory.INT, None)),
    BuiltinMember.ARRAY_REMOVE_ITEM: BuiltinCallSignature(TypeCategory.INT, (None,)),
    BuiltinMember.ARRAY_FIND: BuiltinCallSignature(TypeCategory.INT, (None,), mutates_receiver=False),
    BuiltinMember.ARRAY_FIND_STRUCT: BuiltinCallSignature(
        TypeCategory.INT, (TypeCategory.NAME, None), mutates_receiver=False
    ),
    BuiltinMember.ARRAY_SORT: BuiltinCallSignature(None, (TypeCategory.DELEGATE,)),
}
