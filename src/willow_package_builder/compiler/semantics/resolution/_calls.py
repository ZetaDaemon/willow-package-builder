from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.reference_database import ResolvedMember
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.expressions import (
    ClassLiteralExpression,
    GlobalExpression,
    IdentifierExpression,
    MemberExpression,
    SuperExpression,
)
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier
from willow_package_builder.logging import CompilationError
from willow_package_builder.upackage import FName

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.declarations import FunctionDeclaration
    from willow_package_builder.compiler.syntax.expressions import CallExpression
    from willow_package_builder.upackage import ReferencePath

    from ._expression_resolver import ExpressionResolver


def resolve_class_literal(resolver: ExpressionResolver, path: ReferencePath) -> ReferencePath:
    """Implement ExpressionResolver.resolve_class_literal."""
    package_name = resolver.scope.class_path.get_outer().name
    return resolver.context.references.resolve_class_path(
        path, package_name, resolver.visible_packages(resolver.scope.class_path)
    )


def resolve_static_call_class(resolver: ExpressionResolver, expression: CallExpression) -> ReferencePath | None:
    """Implement ExpressionResolver.resolve_static_call_class."""
    match expression.callee:
        case MemberExpression(object=MemberExpression(object=ClassLiteralExpression(path=path), name=qualifier)) if (
            qualifier == FName(FunctionModifier.STATIC.text)
        ):
            return resolve_class_literal(resolver, path)

        case _:
            return None


def resolve_state_function(resolver: ExpressionResolver, name: FName) -> ResolvedMember[FunctionDeclaration] | None:
    """Implement ExpressionResolver.resolve_state_function."""
    state_name = resolver.scope.state_name
    if state_name is None:
        return None

    for owner, declaration in resolver.context.references.iter_class_hierarchy(
        resolver.scope.class_path, resolver.context.parents
    ):
        for state in declaration.states:
            if state.name != state_name:
                continue

            for function in state.functions:
                if function.name == name:
                    if FunctionModifier.FINAL in function.modifiers or FunctionModifier.STATIC in function.modifiers:
                        msg = f"Direct calls to state functions are not supported: {owner + state.name + name}"
                        raise NotImplementedError(msg)

                    return ResolvedMember(owner, function)

    return None


def resolve_unqualified_super(resolver: ExpressionResolver, name: FName) -> ResolvedMember[FunctionDeclaration]:
    """Implement ExpressionResolver.resolve_unqualified_super."""
    class_path = resolver.scope.class_path
    state_name = resolver.scope.state_name
    parents = resolver.context.parents
    references = resolver.context.references
    parent = parents[class_path]

    if state_name is not None:
        class_scope = class_path

        if parent is not None:
            for owner, declaration in references.iter_class_hierarchy(parent, parents):
                for state in declaration.states:
                    if state.name != state_name:
                        continue

                    if class_scope == class_path:
                        class_scope = owner

                    for function in state.functions:
                        if function.name == name:
                            return ResolvedMember(owner, function, state_name=state.name)

        return references.resolve_function(class_scope, name, parents)

    if parent is None:
        msg = f"Cannot call super.{name} because {class_path} has no superclass"
        raise CompilationError(msg)

    return references.resolve_function(parent, name, parents)


def resolve_call(resolver: ExpressionResolver, expression: CallExpression) -> ResolvedMember[FunctionDeclaration]:
    """Implement ExpressionResolver.resolve_call."""
    static_class = resolve_static_call_class(resolver, expression)
    if static_class is not None and isinstance(expression.callee, MemberExpression):
        member = resolver.context.references.resolve_function(
            static_class, expression.callee.name, resolver.context.parents
        )
        if FunctionModifier.STATIC not in member.declaration.modifiers:
            msg = f"{static_class}.{member.declaration.name} is not static"
            raise CompilationError(msg)

        return member

    delegate = resolver.resolve_delegate_call(expression)
    if delegate is not None:
        return delegate

    match expression.callee:
        case GlobalExpression(name=name):
            return resolver.context.references.resolve_function(
                resolver.scope.class_path, name, resolver.context.parents
            )

        case SuperExpression(ancestor=None, name=name):
            return resolve_unqualified_super(resolver, name)

        case SuperExpression(ancestor=ancestor, name=name):
            class_path = resolver.scope.class_path
            parent = resolver.context.parents[class_path]
            references = resolver.context.references

            while parent is not None:
                if parent.name == ancestor:
                    return references.resolve_function(parent, name, resolver.context.parents)

                parent = resolver.context.parents[parent]

            msg = f"{ancestor} is not a superclass of {class_path}"
            raise CompilationError(msg)

        case IdentifierExpression(name=name):
            state_function = resolve_state_function(resolver, name)
            if state_function is not None:
                return state_function

            return resolver.context.references.resolve_function(
                resolver.scope.class_path, name, resolver.context.parents
            )

        case MemberExpression():
            receiver = resolver.type_of(expression.callee.object)

            if receiver.category not in (TypeCategory.OBJECT, TypeCategory.INTERFACE):
                msg = f"Function calls on {receiver.category.value} are not implemented yet"
                raise NotImplementedError(msg)

            if receiver.declaration_path is None:
                msg = "Object type has no declaring class"
                raise ValueError(msg)

            return resolver.context.references.resolve_function(
                receiver.declaration_path, expression.callee.name, resolver.context.parents
            )

        case _:
            msg = "This function-call target is not implemented yet"
            raise NotImplementedError(msg)
