from typing import TYPE_CHECKING

from willow_package_builder.compiler.semantics.types import ResolvedType, TypeCategory
from willow_package_builder.compiler.syntax.declarations import (
    FunctionDeclaration,
    ParameterDeclaration,
    TypeReference,
    VariableDeclaration,
)
from willow_package_builder.compiler.syntax.expressions import CallExpression, Expression, IdentifierExpression
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier, ParameterModifier
from willow_package_builder.compiler.syntax.statements import (
    AssignmentStatement,
    ExpressionStatement,
    FunctionBody,
    ReturnStatement,
)
from willow_package_builder.upackage import FName, ReferencePath

if TYPE_CHECKING:
    from willow_package_builder.compiler.syntax.statements import Statement
    from willow_package_builder.logging import SourceLocation

    from .reference_database import ResolvedMember
    from .resolution import ExpressionResolver


def delegate_property_name(name: FName) -> FName:
    """Return the generated storage name for a delegate declaration."""
    return FName(f"__{name}__Delegate")


def delegate_property_declaration(owner: ReferencePath, function: FunctionDeclaration) -> VariableDeclaration:
    """Describe the storage associated with a delegate declaration."""
    return VariableDeclaration(
        name=delegate_property_name(function.name),
        type_ref=TypeReference(ReferencePath("delegate"), (TypeReference(owner + function.name),)),
        location=function.location,
    )


def is_delegate_storage(name: FName, owner: ReferencePath, signature: ReferencePath) -> bool:
    """Check whether a property stores its owner's delegate declaration."""
    return signature.outer == owner and name == delegate_property_name(signature.name)


def delegate_parameter_type(resolved: ResolvedType) -> TypeReference:
    """Build a qualified parameter type for a generated delegate helper."""
    if resolved.category in (TypeCategory.ARRAY, TypeCategory.CLASS):
        return TypeReference(
            ReferencePath(resolved.category.value),
            tuple(delegate_parameter_type(argument) for argument in resolved.arguments),
        )

    if resolved.category is TypeCategory.DELEGATE:
        signature = resolved.declaration_path
        if signature is None:
            msg = "Resolved delegate type has no signature path"
            raise ValueError(msg)

        return TypeReference(ReferencePath("delegate"), (TypeReference(signature),))

    if resolved.declaration_path is not None:
        return TypeReference(resolved.declaration_path)

    if resolved.category in (
        TypeCategory.BYTE,
        TypeCategory.INT,
        TypeCategory.BOOL,
        TypeCategory.FLOAT,
        TypeCategory.STRING,
        TypeCategory.NAME,
    ):
        return TypeReference(ReferencePath(resolved.category.value))

    msg = f"Cannot generate a delegate parameter for {resolved}"
    raise ValueError(msg)


def delegate_forwarder_parameters(
    signature: ResolvedMember[FunctionDeclaration],
    supplied: tuple[bool, ...],
    resolver: ExpressionResolver,
    location: SourceLocation | None,
) -> tuple[list[ParameterDeclaration], list[Expression | None]]:
    """Build helper parameters and arguments forwarded to the delegate."""
    signature_path = signature.owner_class + signature.declaration.name
    callback_name = FName("__WPB_Callback")

    parameters = [
        ParameterDeclaration(
            name=callback_name,
            type_ref=TypeReference(ReferencePath("delegate"), (TypeReference(signature_path),)),
            location=location,
        )
    ]
    arguments: list[Expression | None] = []
    signature_parameters = signature.declaration.parameters

    if len(supplied) > len(signature_parameters):
        msg = "Delegate forwarder has more arguments than its signature"
        raise ValueError(msg)

    for index, present in enumerate(supplied):
        if not present:
            arguments.append(None)
            continue

        original = signature_parameters[index]
        resolved = resolver.resolve_declared_type(original.type_ref, signature.owner_class)
        name = FName(f"__WPB_Argument_{index}")

        parameters.append(
            ParameterDeclaration(
                name=name,
                type_ref=delegate_parameter_type(resolved),
                modifiers=tuple(
                    modifier for modifier in original.modifiers if modifier is not ParameterModifier.OPTIONAL
                ),
                array_dimension=original.array_dimension,
                location=location,
            )
        )
        arguments.append(IdentifierExpression(name))

    return parameters, arguments


def make_delegate_forwarder(
    name: FName,
    signature: ResolvedMember[FunctionDeclaration],
    supplied: tuple[bool, ...],
    resolver: ExpressionResolver,
    location: SourceLocation | None,
) -> tuple[FunctionDeclaration, FunctionBody]:
    """Build a function that invokes a delegate through local parameter storage."""
    parameters, arguments = delegate_forwarder_parameters(signature, supplied, resolver, location)
    invocation = CallExpression(IdentifierExpression(parameters[0].name), arguments)

    resolved_return = resolver.resolve_declared_type(signature.declaration.return_type, signature.owner_class)
    return_type = None if resolved_return.category is TypeCategory.VOID else delegate_parameter_type(resolved_return)

    locals_: list[VariableDeclaration] = []
    statements: list[Statement]

    if return_type is None:
        statements = [ExpressionStatement(invocation, location=location)]
    elif resolved_return.category is TypeCategory.STRUCT:
        result_name = FName("__WPB_Result")
        locals_.append(VariableDeclaration(name=result_name, type_ref=return_type, location=location))
        statements = [
            AssignmentStatement(IdentifierExpression(result_name), invocation, location=location),
            ReturnStatement(IdentifierExpression(result_name), location=location),
        ]
    else:
        statements = [ReturnStatement(invocation, location=location)]

    declaration = FunctionDeclaration(
        name=name,
        return_type=return_type,
        parameters=parameters,
        modifiers=(FunctionModifier.PRIVATE, FunctionModifier.STATIC, FunctionModifier.FINAL),
        has_body=True,
        location=location,
    )
    return declaration, FunctionBody(locals_, statements)
