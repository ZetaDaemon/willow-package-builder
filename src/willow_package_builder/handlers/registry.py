import sys
from contextlib import nullcontext
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from inspect import getsourcefile, getsourcelines, isabstract
from pathlib import Path
from typing import TYPE_CHECKING

from willow_package_builder.games import get_game
from willow_package_builder.handlers.classes.class_handler import ClassHandler
from willow_package_builder.logging import (
    CompilationError,
    PackageBuilderError,
    SourceLocation,
    error_context,
)

from .classes import CLASS_HANDLERS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from willow_package_builder.compiler.semantics.reference_database import ReferenceDatabase
    from willow_package_builder.games import TargetGame
    from willow_package_builder.package_config import PackageConfig
    from willow_package_builder.upackage import ReferencePath


def _handler_error(handler: type[ClassHandler], message: str) -> CompilationError:
    """Locate an invalid handler declaration when reporting an error."""
    filename: str | None = None
    location: SourceLocation | None = None

    try:
        filename = getsourcefile(handler)
        _, line = getsourcelines(handler)
        location = SourceLocation(line, 1)
    except OSError, TypeError:
        pass

    source_context = (
        error_context(source=Path(filename), location=location)
        if filename is not None
        else nullcontext()
    )

    with source_context, error_context(label=f"Handler {handler.__qualname__}"):
        return CompilationError(message)


def _build_class_registry(
    handlers: Iterable[type[ClassHandler]],
) -> dict[tuple[TargetGame | None, ReferencePath], type[ClassHandler]]:
    """Index class handlers and reject conflicting registrations."""
    registry: dict[tuple[TargetGame | None, ReferencePath], type[ClassHandler]] = {}

    for handler in handlers:
        key = (handler.GAME, handler.CLASS_PATH)
        existing = registry.get(key)

        if existing is not None:
            msg = (
                "Multiple handlers target the same class and game\n"
                f"Class: {handler.CLASS_PATH}; game: {handler.GAME}\n"
                f"First handler: {existing.__module__}.{existing.__qualname__}"
            )
            raise _handler_error(handler, msg)

        overlap = handler.EXTRA_FIELDS.keys() & handler.HANDLED_PROPERTIES

        if overlap:
            names = ", ".join(sorted(str(name) for name in overlap))
            msg = f"Fields cannot be both extra fields and handled properties\nFields: {names}"
            raise _handler_error(handler, msg)

        registry[key] = handler

    return registry


CLASS_HANDLER_REGISTRY = _build_class_registry(CLASS_HANDLERS)


def configure_class_handlers(packages: Iterable[PackageConfig]) -> None:
    """Register built-in handlers and handlers supplied by build packages."""
    handlers = list(CLASS_HANDLERS)
    for config in packages:
        handlers.extend(load_package_handlers(config.directory))

    registry = _build_class_registry(handlers)
    CLASS_HANDLER_REGISTRY.clear()
    CLASS_HANDLER_REGISTRY.update(registry)


def get_class_handler(
    class_path: ReferencePath,
    references: ReferenceDatabase,
    parents: Mapping[ReferencePath, ReferencePath | None],
) -> type[ClassHandler] | None:
    """Find the nearest applicable handler in the class hierarchy."""
    target = get_game().TARGET

    for path, _ in references.iter_class_hierarchy(class_path, parents):
        handler = CLASS_HANDLER_REGISTRY.get((target, path))

        if handler is None:
            handler = CLASS_HANDLER_REGISTRY.get((None, path))

        if handler is not None:
            return handler

    return None


def load_package_handlers(directory: Path) -> tuple[type[ClassHandler], ...]:
    """Load handlers exported by a package's Handlers module."""
    handler_directory = directory / "Handlers"
    initializer = handler_directory / "__init__.py"
    with error_context(source=initializer), error_context(label="Loading custom handlers"):
        if not initializer.is_file():
            return ()

        module_name = (
            "_wpb_handlers_" + sha256(str(directory.resolve()).encode("utf-8")).hexdigest()
        )
        spec = spec_from_file_location(
            module_name, initializer, submodule_search_locations=[str(handler_directory)]
        )
        if spec is None or spec.loader is None:
            msg = "Cannot create a module loader for the handlers"
            raise CompilationError(msg)

        module = module_from_spec(spec)
        sys.modules[module_name] = module

        try:
            spec.loader.exec_module(module)
        except SyntaxError as error:
            source = Path(error.filename) if error.filename else initializer
            location = (
                SourceLocation(error.lineno, error.offset)
                if error.lineno is not None and error.offset is not None
                else None
            )
            with error_context(source=source, location=location):
                msg = f"Invalid handler Python syntax\n{error.msg}"
                raise CompilationError(msg) from error

        except PackageBuilderError:
            raise
        except Exception as error:
            source = initializer
            location: SourceLocation | None = None
            handler_root = handler_directory.resolve()
            traceback = error.__traceback__

            while traceback is not None:
                frame_source = Path(traceback.tb_frame.f_code.co_filename).resolve()

                if frame_source.is_relative_to(handler_root):
                    source = frame_source
                    location = SourceLocation(traceback.tb_lineno, 1)

                traceback = traceback.tb_next

            with error_context(source=source, location=location):
                msg = f"Failed to import handlers\n{type(error).__name__}: {error}"
                raise CompilationError(msg) from error

        handlers = getattr(module, "CLASS_HANDLERS", ())
        if not isinstance(handlers, tuple):
            msg = "CLASS_HANDLERS must be a tuple"
            raise CompilationError(msg)

        for handler in handlers:
            if (
                not isinstance(handler, type)
                or not issubclass(handler, ClassHandler)
                or isabstract(handler)
            ):
                msg = f"{handler!r} must be a concrete ClassHandler subclass"
                raise CompilationError(msg)

        return handlers
