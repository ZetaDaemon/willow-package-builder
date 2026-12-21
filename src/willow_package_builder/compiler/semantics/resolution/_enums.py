from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import EnumMemberExpression
from willow_package_builder.logging import CompilationError, UnknownPropertyError
from willow_package_builder.upackage import ReferencePath

if TYPE_CHECKING:
    from willow_package_builder.upackage import FName

    from ._expression_resolver import ExpressionResolver


def resolve_enum_value(
    resolver: ExpressionResolver, reference: ReferencePath | FName, *, expected_enum: ReferencePath | None = None
) -> EnumMemberExpression | None:
    """Implement ExpressionResolver.resolve_enum_value."""
    if isinstance(reference, ReferencePath) and reference.outer is not None and not reference.outer.is_none():
        return _resolve_qualified_enum_member(resolver, reference)

    name = reference.name if isinstance(reference, ReferencePath) else reference

    if expected_enum is not None:
        return _resolve_enum_member_hint(resolver, name, expected_enum)

    return _resolve_bare_enum_member(resolver, name)


def _resolve_qualified_enum_member(
    resolver: ExpressionResolver, enum_reference: ReferencePath
) -> EnumMemberExpression | None:
    # A variable takes precedence over interpreting a dotted expression
    # as an enum reference.
    try:
        resolver.scope.resolve_variable(enum_reference.base)
    except UnknownPropertyError:
        pass
    else:
        return None

    references = resolver.context.references
    parents = resolver.context.parents
    package = resolver.scope.class_path.get_outer().name
    visible = resolver.visible_packages(resolver.scope.class_path)
    enum_reference, member_name = enum_reference.split(require_outer=True)

    if enum_reference.outer is None:
        enum_name = enum_reference.name
        resolved = references.find_member_type(resolver.scope.class_path, enum_name, parents)

        if resolved is None:
            resolved = references.find_visible_member_type(enum_name, package, visible)
    else:
        # PackageName.ClassName.EnumName
        if len(enum_reference.full_split()) != 3:  # noqa: PLR2004
            return None

        owner, enum_name = enum_reference.split(require_outer=True)
        if owner not in references.classes:
            return None

        owner = references.resolve_class_path(owner, package, visible)
        resolved = references.find_member_type(owner, enum_name, parents)

    if resolved is None or resolved.category is not TypeCategory.ENUM:
        return None

    path = resolved.declaration_path
    if path is None:
        msg = f"Enum {enum_reference} has no declaration path"
        raise ValueError(msg)

    owner, enum_name = path.split(require_outer=True)
    declaration = references.resolve_enum(owner, enum_name, parents).declaration

    if member_name not in declaration.members:
        msg = f"Unknown enum member {member_name} in {path}"
        raise CompilationError(msg)

    return EnumMemberExpression(path, declaration.members.index(member_name))


def _resolve_enum_member_hint(
    resolver: ExpressionResolver, name: FName, enum_path: ReferencePath
) -> EnumMemberExpression | None:
    try:
        resolver.scope.resolve_variable(name)
    except UnknownPropertyError:
        pass
    else:
        return None

    references = resolver.context.references
    parents = resolver.context.parents
    owner, enum_name = enum_path.split(require_outer=True)
    member = references.resolve_enum(owner, enum_name, parents)

    if not references.is_subclass(resolver.scope.class_path, member.owner_class, parents):
        return None

    declaration = member.declaration
    if name not in declaration.members:
        return None

    return EnumMemberExpression(member.owner_class + declaration.name, declaration.members.index(name))


def _resolve_bare_enum_member(resolver: ExpressionResolver, name: FName) -> EnumMemberExpression | None:
    try:
        resolver.scope.resolve_variable(name)
    except UnknownPropertyError:
        pass
    else:
        return None

    for owner, declaration in resolver.context.references.iter_class_hierarchy(
        resolver.scope.class_path, resolver.context.parents
    ):
        matches = [enum for enum in declaration.enums if name in enum.members]
        if len(matches) > 1:
            msg = f"Ambiguous enum member {name} on {owner}"
            raise CompilationError(msg)

        if matches:
            enum = matches[0]
            return EnumMemberExpression(owner + enum.name, enum.members.index(name))

    return None
