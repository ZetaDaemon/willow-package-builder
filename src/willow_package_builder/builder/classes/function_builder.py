from dataclasses import dataclass, field
from hashlib import sha256
from typing import TYPE_CHECKING, cast

from willow_package_builder.build_fingerprints import builder_code_fingerprint
from willow_package_builder.build_settings import get_build_settings
from willow_package_builder.builder.build_component import BuildComponent
from willow_package_builder.compiler.cache.function_cache import (
    CachedFunctionBody,
    function_environment_fingerprint,
    function_token_fingerprint,
    read_cached_function_body,
    write_cached_function_body,
)
from willow_package_builder.compiler.codegen import FunctionEmitter
from willow_package_builder.compiler.semantics.delegate_lowering import DelegateCallLowering
from willow_package_builder.compiler.semantics.delegates import make_delegate_forwarder
from willow_package_builder.compiler.semantics.function_body_validator import FunctionBodyValidator
from willow_package_builder.compiler.semantics.resolution import ExpressionResolver
from willow_package_builder.compiler.semantics.scope import FunctionScope
from willow_package_builder.compiler.semantics.types import TypeCategory
from willow_package_builder.compiler.syntax.declarations import FunctionCategory, VariableDeclaration
from willow_package_builder.compiler.syntax.expressions import CallExpression, ClassLiteralExpression, MemberExpression
from willow_package_builder.compiler.syntax.modifiers import FunctionModifier, ParameterModifier
from willow_package_builder.compiler.syntax.parser import FunctionParser
from willow_package_builder.compiler.syntax.statements import FunctionBody
from willow_package_builder.games import get_game
from willow_package_builder.logging import CompilationError, error_context, info
from willow_package_builder.package_config import collect_visible_packages
from willow_package_builder.payloads.class_payload import (
    FunctionFlags,
    UClassPayload,
    UFunctionPayload,
    UScriptStatePayload,
)
from willow_package_builder.payloads.property_payloads import PropertyFlags
from willow_package_builder.upackage import (
    CORE_FUNCTION_PATH,
    CORE_STATE_PATH,
    RETURN_VALUE_NAME,
    FName,
    ObjectFlags,
    ReferencePath,
    UObject,
)

from .prepared_function import PreparedFunction

if TYPE_CHECKING:
    from willow_package_builder.builder.references import PackageReferences
    from willow_package_builder.compiler.syntax.declarations import FunctionDeclaration
    from willow_package_builder.compiler.syntax.expressions import Expression
    from willow_package_builder.logging import SourceLocation
    from willow_package_builder.payloads.class_payload import UStatePayload
    from willow_package_builder.payloads.property_payloads import UPropertyPayload

    from .exports import ClassExport
    from .property_builder import PropertyBuilder

FUNCTION_MODIFIER_FLAGS: dict[FunctionModifier, FunctionFlags] = {
    # Implementation and dispatch
    FunctionModifier.NATIVE: FunctionFlags.NATIVE,
    FunctionModifier.STATIC: FunctionFlags.STATIC,
    FunctionModifier.FINAL: FunctionFlags.FINAL,
    # Access
    FunctionModifier.PRIVATE: FunctionFlags.PRIVATE,
    FunctionModifier.PROTECTED: FunctionFlags.PROTECTED,
    FunctionModifier.PUBLIC: FunctionFlags.PUBLIC,
    # Execution
    FunctionModifier.EXEC: FunctionFlags.EXEC,
    FunctionModifier.ITERATOR: FunctionFlags.ITERATOR,
    FunctionModifier.LATENT: FunctionFlags.LATENT,
    FunctionModifier.SINGULAR: FunctionFlags.SINGULAR,
    FunctionModifier.SIMULATED: FunctionFlags.SIMULATED,
    # Networking
    FunctionModifier.CLIENT: FunctionFlags.NET | FunctionFlags.NET_CLIENT,
    FunctionModifier.SERVER: FunctionFlags.NET | FunctionFlags.NET_SERVER,
    FunctionModifier.RELIABLE: FunctionFlags.NET_RELIABLE,
    FunctionModifier.UNRELIABLE: FunctionFlags.NONE,
}


def _parse_parameter_defaults(function: FunctionDeclaration, resolver: ExpressionResolver) -> list[Expression | None]:
    defaults: list[Expression | None] = []
    owner = resolver.scope.class_path

    for parameter in function.parameters:
        if parameter.default_tokens is None:
            defaults.append(None)
            continue

        with error_context(source=resolver.context.loader.source_path(owner), location=parameter.location):
            if ParameterModifier.OPTIONAL not in parameter.modifiers:
                msg = "Non-optional parameter cannot have a default"
                raise CompilationError(msg)

            parser = FunctionParser.from_tokens(parameter.default_tokens, resolver)
            defaults.append(parser.parse_default_expression())

    return defaults


@dataclass
class FunctionBuilder(BuildComponent):
    references: PackageReferences
    properties: PropertyBuilder

    _generated_functions: dict[ReferencePath, tuple[FunctionDeclaration, FunctionBody]] = field(
        default_factory=dict, init=False, repr=False
    )
    _function_environment_hash: str | None = field(default=None, init=False, repr=False)

    def _register_generated_function(
        self, class_path: ReferencePath, function: FunctionDeclaration, body: FunctionBody
    ) -> ReferencePath:
        exports = self.classes[class_path]
        path = class_path + function.name

        if any(existing.name == function.name for existing in exports.declaration.functions):
            msg = f"Generated function conflicts with an existing declaration: {path}"
            raise CompilationError(msg)

        exports.declaration.functions.append(function)
        self._generated_functions[path] = (function, body)
        return path

    def _make_delegate_forwarder(
        self, resolver: ExpressionResolver, expression: CallExpression, location: SourceLocation | None
    ) -> CallExpression:
        signature = resolver.resolve_delegate_call(expression)
        if signature is None:
            msg = "Cannot generate a forwarding function for a non-delegate call"
            raise CompilationError(msg)

        # Validate the original call before replacing its parameters.
        FunctionBodyValidator(resolver).validate_expression(expression)

        class_path = resolver.scope.class_path
        used_names = {
            member.name
            for _, declaration in self.context.references.iter_class_hierarchy(class_path, self.context.parents)
            for member in (
                *declaration.functions,
                *declaration.variables,
                *declaration.constants,
                *declaration.enums,
                *declaration.structs,
                *declaration.states,
            )
        }

        index = 0
        name = FName(f"__WPB_InvokeDelegate_{index}")
        while name in used_names:
            index += 1
            name = FName(f"__WPB_InvokeDelegate_{index}")

        supplied = tuple(argument is not None for argument in expression.arguments)
        function, body = make_delegate_forwarder(name, signature, supplied, resolver, location)
        self._register_generated_function(class_path, function, body)

        callee = MemberExpression(
            MemberExpression(ClassLiteralExpression(class_path), FName(FunctionModifier.STATIC.text)), name
        )
        arguments: list[Expression | None] = [
            expression.callee,
            *[argument for argument in expression.arguments if argument is not None],
        ]
        return CallExpression(callee, arguments)

    def _process_function_parameters(
        self,
        function: FunctionDeclaration,
        function_payload: UFunctionPayload,
        function_object: UObject,
        class_path: ReferencePath,
    ) -> list[UObject]:
        properties: list[UObject] = []

        for parameter in function.parameters:
            with error_context(source=self.context.loader.source_path(class_path), location=parameter.location):
                if parameter.array_dimension != 1 and ParameterModifier.OPTIONAL in parameter.modifiers:
                    msg = "Optional fixed-array parameters are not implemented yet"
                    raise NotImplementedError(msg)

                parameter_flags = PropertyFlags.PARAM

                for modifier in parameter.modifiers:
                    match modifier:
                        case ParameterModifier.OUT:
                            parameter_flags |= PropertyFlags.OUT_PARAM
                            function_payload.function_flags |= FunctionFlags.HAS_OUT_PARAMS

                        case ParameterModifier.CONST:
                            parameter_flags |= PropertyFlags.CONST

                        case ParameterModifier.OPTIONAL:
                            parameter_flags |= PropertyFlags.OPTIONAL_PARAM

                        case ParameterModifier.COERCE:
                            parameter_flags |= PropertyFlags.COERCE_PARAM

                        case _:
                            msg = f"Unsupported parameter modifier {modifier.value!r}"
                            raise NotImplementedError(msg)

                properties.append(
                    self.properties.create_property(
                        function_object,
                        VariableDeclaration(
                            name=parameter.name,
                            type_ref=parameter.type_ref,
                            array_dimension=parameter.array_dimension,
                            array_dimension_name=parameter.array_dimension_name,
                            location=parameter.location,
                        ),
                        class_path,
                        parameter_flags,
                    )
                )

        return properties

    @staticmethod
    def _validate_override(
        function: FunctionDeclaration, inherited: FunctionDeclaration, path: ReferencePath, base_path: ReferencePath
    ) -> None:
        if FunctionModifier.FINAL in inherited.modifiers:
            msg = f"{path} cannot override final function {base_path}"
            raise CompilationError(msg)

        inherited_modifiers = set(inherited.modifiers) - {FunctionModifier.NATIVE, FunctionModifier.SIMULATED}
        override_modifiers = set(function.modifiers) - {FunctionModifier.SIMULATED}

        if (
            inherited_modifiers != override_modifiers
            or inherited.return_type != function.return_type
            or len(inherited.parameters) != len(function.parameters)
            or any(
                base.type_ref != derived.type_ref
                or base.array_dimension != derived.array_dimension
                or set(base.modifiers) != set(derived.modifiers)
                for base, derived in zip(inherited.parameters, function.parameters, strict=True)
            )
        ):
            msg = f"Override {path} must match the declaration of {base_path}"
            raise CompilationError(msg)

    def _resolve_super_function(self, class_path: ReferencePath, function: FunctionDeclaration) -> ReferencePath:
        parent = self.context.parents[class_path]
        if parent is None:
            return ReferencePath()

        references = self.context.references
        for owner, declaration in references.iter_class_hierarchy(parent, self.context.parents):
            for inherited in declaration.functions:
                if inherited.name != function.name:
                    continue

                path = class_path + function.name
                base_path = owner + inherited.name

                self._validate_override(function, inherited, path, base_path)

                return self.references.function_reference(base_path)
        return ReferencePath()

    def _resolve_class_function_for_state(
        self, class_path: ReferencePath, state_path: ReferencePath, function: FunctionDeclaration
    ) -> ReferencePath:
        """Find the class-level function shadowed by a state function."""
        for owner, declaration in self.context.references.iter_class_hierarchy(class_path, self.context.parents):
            for inherited in declaration.functions:
                if inherited.name != function.name:
                    continue

                base_path = owner + inherited.name
                self._validate_override(function, inherited, state_path + function.name, base_path)
                return self.references.function_reference(base_path)

        return ReferencePath()

    def _resolve_super_state_function(
        self, class_path: ReferencePath, state_path: ReferencePath, function: FunctionDeclaration
    ) -> ReferencePath:
        state_name = state_path.name
        parent = self.context.parents[class_path]
        if parent is None:
            return self._resolve_class_function_for_state(class_path, state_path, function)

        for owner, declaration in self.context.references.iter_class_hierarchy(parent, self.context.parents):
            for state in declaration.states:
                if state.name != state_name:
                    continue

                for inherited in state.functions:
                    if inherited.name != function.name:
                        continue

                    base_path = owner + state.name + inherited.name
                    self._validate_override(function, inherited, state_path + function.name, base_path)

                    class_outer = self.references.class_object_reference(owner)

                    if owner.get_outer().name == self.config.name:
                        reference = class_outer + state.name + inherited.name
                        return self.package.lookup_object_by_path(reference).reference()

                    state_outer = self.references.ensure_import(state.name, class_outer, *CORE_STATE_PATH.full_split())
                    return self.references.ensure_import(inherited.name, state_outer, *CORE_FUNCTION_PATH.full_split())

        return self._resolve_class_function_for_state(class_path, state_path, function)

    def _load_or_parse_function_body(
        self, function: FunctionDeclaration, resolver: ExpressionResolver, function_path: ReferencePath
    ) -> FunctionBody:
        """Load a parsed body or parse and cache it before lowering."""
        environment_hash = self._function_environment_hash
        if environment_hash is None:
            msg = "Function cache environment has not been initialized"
            raise RuntimeError(msg)

        source = self.context.loader.source_path(resolver.scope.class_path)
        token_hash = function_token_fingerprint(function, function_path=function_path, source=source)
        cache_key = sha256(str(function_path).encode("utf-8")).hexdigest()
        cache_path = self.config.directory / ".willow-cache" / "functions" / f"{cache_key}.pickle"

        body = None
        if not get_build_settings().re_cache:
            body = read_cached_function_body(cache_path, token_hash=token_hash, environment_hash=environment_hash)

        if body is not None:
            for local in body.function_locals:
                resolver.resolve_local_array_dimension(local)
                resolver.scope.add_local(local)

            return body

        body = FunctionParser.from_function_body(function, resolver).parse_function_body()

        write_cached_function_body(
            cache_path, CachedFunctionBody(token_hash=token_hash, environment_hash=environment_hash, body=body)
        )
        return body

    def _prepare_function(
        self,
        function: FunctionDeclaration,
        class_path: ReferencePath,
        owner_payload: UClassPayload | UStatePayload,
        owner_reference: ReferencePath,
        *,
        body: FunctionBody | None = None,
    ) -> PreparedFunction:
        function_class = self.references.class_object_reference(CORE_FUNCTION_PATH)
        supported_modifiers = {
            FunctionModifier.STATIC,
            FunctionModifier.PROTECTED,
            FunctionModifier.SIMULATED,
            FunctionModifier.RELIABLE,
            FunctionModifier.SERVER,
            FunctionModifier.PRIVATE,
            FunctionModifier.FINAL,
        }

        if FunctionModifier.NATIVE in function.modifiers:
            msg = f"Cannot compile native function {function.name}"
            raise CompilationError(msg)

        flags = FunctionFlags.DEFINED
        match function.func_category:
            case FunctionCategory.EVENT:
                flags = flags | FunctionFlags.EVENT

            case FunctionCategory.DELEGATE:
                flags = flags | FunctionFlags.DELEGATE

            case _:
                pass

        for modifier in function.modifiers:
            if modifier not in supported_modifiers:
                msg = f"Unsupported function modifier {modifier!r} on {function.name}"
                raise NotImplementedError(msg)

            flag = FUNCTION_MODIFIER_FLAGS[modifier]

            flags |= flag

        super_function = (
            self._resolve_super_function(class_path, function)
            if isinstance(owner_payload, UClassPayload)
            else self._resolve_super_state_function(class_path, owner_reference, function)
        )

        if not super_function.is_none() and self._inherits_event_flag(
            class_path,
            function.name,
            state_name=(owner_reference.name if isinstance(owner_payload, UScriptStatePayload) else None),
        ):
            flags |= FunctionFlags.EVENT

        if flags & FunctionFlags.NET and super_function.is_none():
            msg = "Only overrides of existing networked functions are supported"
            raise NotImplementedError(msg)

        scope = FunctionScope(
            class_path,
            function,
            self.context.references,
            self.context.parents,
            state_name=(owner_reference.name if isinstance(owner_payload, UScriptStatePayload) else None),
        )

        resolver = ExpressionResolver(self.context, scope)

        is_interface = self.context.references.classes[class_path].is_interface

        if is_interface and function.has_body:
            msg = f"Interface function {class_path}.{function.name} cannot have a body"
            raise CompilationError(msg)

        if body is not None:
            if not function.has_body:
                msg = "A supplied function body requires has_body=True"
                raise ValueError(msg)

            for local in body.function_locals:
                resolver.resolve_local_array_dimension(local)
                scope.add_local(local)

        elif function.has_body:
            body = self._load_or_parse_function_body(function, resolver, owner_reference + function.name)

        else:
            flags &= ~FunctionFlags.DEFINED
            body = FunctionBody([], [])

        DelegateCallLowering(resolver, self._make_delegate_forwarder).rewrite_body(body)

        parameter_defaults = _parse_parameter_defaults(function, resolver)
        FunctionBodyValidator(resolver).validate_parameter_defaults(parameter_defaults)

        locals_ = body.function_locals

        return_type = self.context.references.resolve_type(
            function.return_type,
            class_path,
            collect_visible_packages(self.config, self.context.packages),
            self.context.parents,
        )

        if return_type.category not in (
            TypeCategory.VOID,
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
            TypeCategory.STRUCT,
            TypeCategory.DELEGATE,
        ):
            msg = f"Function return type is not supported yet: {return_type}"
            raise NotImplementedError(msg)

        function_payload = UFunctionPayload(
            next_field=owner_payload.children,
            super_struct=super_function,
            function_flags=flags,
            friendly_name=function.name,
        )

        function_object = UObject(
            function.name,
            ObjectFlags.PUBLIC_EXPORT,
            owner_reference,
            function_class,
            payload=function_payload,
            source=self.context.loader.source_path(class_path),
            source_location=function.location,
        )

        function_reference = function_object.reference()
        try:
            self.package.lookup_object_by_path(function_reference)
        except KeyError:
            pass
        else:
            msg = f"Function {function.name} conflicts with an existing declaration in {owner_reference}"
            raise CompilationError(msg)

        self.package.add_export(function_object)

        properties: list[UObject] = self._process_function_parameters(
            function, function_payload, function_object, class_path
        )

        if function.return_type is not None:
            properties.append(
                self.properties.create_property(
                    function_object,
                    VariableDeclaration(
                        name=RETURN_VALUE_NAME, type_ref=function.return_type, location=function.location
                    ),
                    class_path,
                    PropertyFlags.PARAM | PropertyFlags.OUT_PARAM | PropertyFlags.RETURN_PARAM,
                )
            )

        for local in locals_:
            with error_context(source=self.context.loader.source_path(class_path), location=local.location):
                resolved = resolver.resolve_declared_type(local.type_ref, class_path)
                if resolved.category is TypeCategory.STRUCT:
                    function_payload.function_flags |= FunctionFlags.HAS_DEFAULTS
                obj = self.properties.create_property(function_object, local, class_path)
                payload = cast("UPropertyPayload", obj.payload)
                payload.array_enum = self.properties.array_enum_reference(local, class_path)
                properties.append(obj)

        for index, obj in enumerate(properties):
            payload = cast("UPropertyPayload", obj.payload)
            payload.next_field = properties[index + 1].reference() if index + 1 < len(properties) else ReferencePath()

        if properties:
            function_payload.children = properties[0].reference()

        prepared_function = PreparedFunction(resolver, body, function_object, parameter_defaults)

        owner_payload.children = function_reference
        owner_payload.function_map[function.name] = function_reference

        return prepared_function

    def _prepare_class_functions(self, class_path: ReferencePath, exports: ClassExport) -> list[PreparedFunction]:
        class_payload = exports.class_object.payload

        if not isinstance(class_payload, UClassPayload):
            msg = f"Class must be linked before building functions: {class_path}"
            raise ValueError(msg)  # noqa: TRY004

        prepared: list[PreparedFunction] = []

        for function in tuple(exports.declaration.functions):
            if class_path + function.name in self._generated_functions:
                continue
            with error_context(source=self.context.loader.source_path(class_path), location=function.location):
                prepared.append(
                    self._prepare_function(function, class_path, class_payload, exports.class_object.reference())
                )

        for state in exports.declaration.states:
            state_path = exports.class_object.reference() + state.name
            state_object = self.package.lookup_object_by_path(state_path)

            if not isinstance(state_object, UObject) or not isinstance(state_object.payload, UScriptStatePayload):
                msg = f"State must be exported before building its functions: {state_path}"
                raise ValueError(msg)  # noqa: TRY004

            for function in state.functions:
                with error_context(source=self.context.loader.source_path(class_path), location=function.location):
                    prepared.append(self._prepare_function(function, class_path, state_object.payload, state_path))

        return prepared

    def _prepare_all_functions(self) -> list[PreparedFunction]:
        prepared: list[PreparedFunction] = []
        self._function_environment_hash = function_environment_fingerprint(
            self.context.references,
            self.context.parents,
            target=get_game().TARGET.value,
            package_name=self.config.name,
            visible_packages=collect_visible_packages(self.config, self.context.packages),
            builder_identity=builder_code_fingerprint(),
        )

        for class_path, exports in self.classes.items():
            prepared.extend(self._prepare_class_functions(class_path, exports))

        while self._generated_functions:
            path, (function, body) = self._generated_functions.popitem()
            class_path = path.get_outer()
            exports = self.classes[class_path]
            payload = exports.class_object.payload

            if not isinstance(payload, UClassPayload):
                msg = f"Class must be linked before building functions: {class_path}"
                raise ValueError(msg)  # noqa: TRY004

            with error_context(source=self.context.loader.source_path(class_path), location=function.location):
                prepared.append(
                    self._prepare_function(function, class_path, payload, exports.class_object.reference(), body=body)
                )

        return prepared

    def build_class_functions(self) -> None:
        info("Preparing function bodies")
        prepared = self._prepare_all_functions()
        info(f"Prepared {len(prepared)} functions")

        info(f"Validating and emitting bytecode for {len(prepared)} functions")

        current_class: ReferencePath | None = None

        for function in prepared:
            scope = function.resolver.scope

            if not scope.function.has_body:
                continue

            if scope.class_path != current_class:
                current_class = scope.class_path
                info(f"Compiling class {current_class}")

            with error_context(
                source=self.context.loader.source_path(scope.class_path), location=scope.function.location
            ):
                payload = cast("UFunctionPayload", function.function_object.payload)
                emitter = FunctionEmitter(function.resolver, self.references, function.function_object)
                payload.script = emitter.emit_body(function)

        info("Validated and emitted bytecode")

    def _inherits_event_flag(self, class_path: ReferencePath, name: FName, *, state_name: FName | None = None) -> bool:
        for _, declaration in self.context.references.iter_class_hierarchy(class_path, self.context.parents):
            if any(
                inherited.name == name and inherited.func_category is FunctionCategory.EVENT
                for inherited in declaration.functions
            ):
                return True

            if state_name is not None:
                for state in declaration.states:
                    if state.name != state_name:
                        continue

                    if any(
                        inherited.name == name and inherited.func_category is FunctionCategory.EVENT
                        for inherited in state.functions
                    ):
                        return True

        return False
