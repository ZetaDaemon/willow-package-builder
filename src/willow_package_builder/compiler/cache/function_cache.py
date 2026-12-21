import json
import pickle
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

from willow_package_builder.compiler.syntax.declarations import OperatorDeclaration
from willow_package_builder.compiler.syntax.statements import FunctionBody

if TYPE_CHECKING:
    from pathlib import Path

    from willow_package_builder.compiler.semantics.reference_database import ReferenceDatabase
    from willow_package_builder.compiler.syntax.declarations import (
        ClassDeclaration,
        FunctionDeclaration,
        StateDeclaration,
        StructDeclaration,
        TypeReference,
        VariableDeclaration,
    )
    from willow_package_builder.upackage import FName, ReferencePath

FUNCTION_BODY_CACHE_VERSION = 1


def _type_environment_data(reference: TypeReference | None) -> object:
    """Describe a declared type without source locations."""
    if reference is None:
        return None

    return (
        str(reference.name),
        tuple(_type_environment_data(argument) for argument in reference.arguments),
        tuple(str(modifier) for modifier in reference.modifiers),
    )


def _function_environment_data(declaration: FunctionDeclaration | OperatorDeclaration) -> dict[str, object]:
    """Describe a callable declaration without its executable body."""
    parameters = [
        (
            str(parameter.name),
            _type_environment_data(parameter.type_ref),
            tuple(str(modifier) for modifier in parameter.modifiers),
            parameter.array_dimension,
            (str(parameter.array_dimension_name) if parameter.array_dimension_name is not None else None),
            (
                tuple((token.category.name, str(token)) for token in parameter.default_tokens)
                if parameter.default_tokens is not None
                else None
            ),
        )
        for parameter in declaration.parameters
    ]

    data: dict[str, object] = {
        "name": str(declaration.name),
        "return_type": _type_environment_data(declaration.return_type),
        "parameters": parameters,
        "modifiers": tuple(str(modifier) for modifier in declaration.modifiers),
        "native_index": declaration.native_index,
        "has_body": declaration.has_body,
    }

    if isinstance(declaration, OperatorDeclaration):
        data["category"] = str(declaration.op_category)
        data["precedence"] = declaration.precedence
    else:
        data["category"] = str(declaration.func_category)

    return data


def _variable_environment_data(declaration: VariableDeclaration) -> object:
    """Describe a property declaration without its source location."""
    return (
        str(declaration.name),
        _type_environment_data(declaration.type_ref),
        declaration.array_dimension,
        (str(declaration.array_dimension_name) if declaration.array_dimension_name is not None else None),
        tuple(str(modifier) for modifier in declaration.modifiers),
    )


def _struct_environment_data(declaration: StructDeclaration) -> dict[str, object]:
    """Describe a struct's inheritance and declared properties."""
    return {
        "name": str(declaration.name),
        "parent": (str(declaration.parent) if declaration.parent is not None else None),
        "modifiers": tuple(str(modifier) for modifier in declaration.modifiers),
        "variables": [_variable_environment_data(variable) for variable in declaration.variables],
    }


def _state_environment_data(declaration: StateDeclaration) -> dict[str, object]:
    """Describe a state's declarations without executable code."""
    return {
        "name": str(declaration.name),
        "parent": (str(declaration.parent) if declaration.parent is not None else None),
        "modifiers": tuple(str(modifier) for modifier in declaration.modifiers),
        "editable": declaration.editable,
        "ignores": tuple(str(name) for name in declaration.ignores),
        "functions": [_function_environment_data(function) for function in declaration.functions],
    }


def _class_environment_data(declaration: ClassDeclaration) -> dict[str, object]:
    """Describe class declarations that can affect function-body parsing."""
    return {
        "name": str(declaration.name),
        "parent": (str(declaration.parent) if declaration.parent is not None else None),
        "within": (str(declaration.within) if declaration.within is not None else None),
        "is_interface": declaration.is_interface,
        "modifiers": [
            (
                str(modifier.name),
                (
                    tuple((token.category.name, str(token)) for token in modifier.arguments)
                    if modifier.arguments is not None
                    else None
                ),
            )
            for modifier in declaration.modifiers
        ],
        "constants": [
            (str(constant.name), tuple((token.category.name, str(token)) for token in constant.value_tokens))
            for constant in declaration.constants
        ],
        "enums": [(str(enum.name), tuple(str(member) for member in enum.members)) for enum in declaration.enums],
        "structs": [_struct_environment_data(struct) for struct in declaration.structs],
        "variables": [_variable_environment_data(variable) for variable in declaration.variables],
        "functions": [_function_environment_data(function) for function in declaration.functions],
        "operators": [_function_environment_data(operator) for operator in declaration.operators],
        "states": [_state_environment_data(state) for state in declaration.states],
    }


def function_environment_fingerprint(
    references: ReferenceDatabase,
    parents: dict[ReferencePath, ReferencePath | None],
    *,
    target: str,
    package_name: FName,
    visible_packages: set[FName],
    builder_identity: str,
) -> str:
    """Fingerprint the declaration environment used to parse function bodies.

    Include loaded declarations, operator definitions, intrinsic classes,
    inheritance, package visibility, target game, and compiler identity.
    Exclude executable bodies and source locations.
    """
    inputs = {
        "version": FUNCTION_BODY_CACHE_VERSION,
        "builder": builder_identity,
        "target": target,
        "package": str(package_name),
        "visible_packages": sorted(str(name) for name in visible_packages),
        "reference_packages": sorted(str(name) for name in references.reference_packages),
        "classes": [
            (str(path), _class_environment_data(declaration))
            for path, declaration in sorted(references.classes.items(), key=lambda item: str(item[0]))
        ],
        "parents": [
            (str(path), str(parent) if parent is not None else None)
            for path, parent in sorted(parents.items(), key=lambda item: str(item[0]))
        ],
        "operators": [
            (str(name), [_function_environment_data(declaration) for declaration in declarations])
            for name, declarations in sorted(references.operators.items(), key=lambda item: str(item[0]))
        ],
        "intrinsics": [
            (str(path), str(definition.parent), str(definition.class_package), str(definition.class_name))
            for path, definition in sorted(references.intrinsics.items(), key=lambda item: str(item[0]))
        ],
    }

    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def function_token_fingerprint(function: FunctionDeclaration, *, function_path: ReferencePath, source: Path) -> str:
    """Fingerprint a function's identity, signature, tokens, and source positions.

    Preserve token text exactly and include locations so cached diagnostics
    never retain positions from an older source layout.
    """
    if function.body_tokens is None:
        msg = f"Function {function_path} has no captured body tokens"
        raise ValueError(msg)

    location = function.location
    inputs = {
        "function": str(function_path),
        "source": source.as_posix(),
        "declaration": _function_environment_data(function),
        "location": (
            (location.line, location.column, (location.source.as_posix() if location.source is not None else None))
            if location is not None
            else None
        ),
        "tokens": [
            (
                token.category.name,
                str(token),
                token.line,
                token.column,
                token.source.as_posix() if token.source is not None else None,
            )
            for token in function.body_tokens
        ],
    }

    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


@dataclass
class CachedFunctionBody:
    """A parsed function body and the inputs required to reuse it safely."""

    token_hash: str
    environment_hash: str
    body: FunctionBody

    version: int = FUNCTION_BODY_CACHE_VERSION


def read_cached_function_body(path: Path, *, token_hash: str, environment_hash: str) -> FunctionBody | None:
    """Load a fresh parsed body when its cache version and inputs match.

    Treat missing, stale, or unreadable cache entries as cache misses.
    """
    try:
        with path.open("rb") as file:
            cached = pickle.load(file)  # noqa: S301

        if (
            not isinstance(cached, CachedFunctionBody)
            or cached.version != FUNCTION_BODY_CACHE_VERSION
            or cached.token_hash != token_hash
            or cached.environment_hash != environment_hash
            or not isinstance(cached.body, FunctionBody)
        ):
            return None
    except OSError, ValueError, TypeError, KeyError, AttributeError, EOFError, ImportError, pickle.UnpicklingError:
        return None
    else:
        return cached.body


def write_cached_function_body(path: Path, cached: CachedFunctionBody) -> None:
    """Persist a parsed body before compilation mutates its syntax nodes."""
    data = pickle.dumps(cached, protocol=pickle.HIGHEST_PROTOCOL)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
