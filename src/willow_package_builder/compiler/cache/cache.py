import contextlib
import pickle
from dataclasses import KW_ONLY, dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from willow_package_builder.build_settings import get_build_settings
from willow_package_builder.compiler.source import tokenize_source
from willow_package_builder.compiler.syntax.declarations import ClassDeclaration
from willow_package_builder.compiler.syntax.parser import DeclarationParser
from willow_package_builder.logging import error_context, info
from willow_package_builder.package_config import CLASSES_DIRECTORY_NAME

from ._portable_pickle import CachePickler, CacheUnpickler

if TYPE_CHECKING:
    from willow_package_builder.compiler.semantics.reference_database import ReferenceDatabase
    from willow_package_builder.package_config import PackageConfig
    from willow_package_builder.upackage import FName


CLASS_CACHE_SCHEMA_VERSION = 27
DECLARATION_PARSER_VERSION = 23


@dataclass
class CachedClass:
    package_name: FName
    source_path: Path
    source_hash: str
    declaration: ClassDeclaration

    schema_version: int = CLASS_CACHE_SCHEMA_VERSION
    parser_version: int = DECLARATION_PARSER_VERSION

    _: KW_ONLY

    reference_only: bool
    dependencies: tuple[tuple[Path, str], ...]


def write_cached_class(path: Path, cached: CachedClass, *, root: Path) -> None:
    """Write a declaration cache with paths relative to its source package."""
    buffer = BytesIO()
    CachePickler(buffer, root=root).dump(cached)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.getvalue())


def read_cached_class(path: Path, *, root: Path) -> CachedClass:
    """Load a declaration cache using the current source package directory."""
    with path.open("rb") as file:
        cached = CacheUnpickler(file, root=root).load()

    if not isinstance(cached, CachedClass):
        msg = f"Cache does not contain a CachedClass: {path}"
        raise ValueError(msg)  # noqa: TRY004

    return cached


def _dependencies_unchanged(dependencies: tuple[tuple[Path, str], ...]) -> bool:
    """Check that every included file still has its cached contents."""
    try:
        return all(sha256(path.read_bytes()).hexdigest() == expected_hash for path, expected_hash in dependencies)
    except OSError:
        return False


def load_or_parse_class(config: PackageConfig, source_path: Path, references: ReferenceDatabase) -> CachedClass:
    reference_only = config.name in references.reference_packages
    source_path = source_path.resolve()
    relative_path = source_path.relative_to(config.directory)

    source_bytes = source_path.read_bytes()
    source_hash = sha256(source_bytes).hexdigest()

    cache_path = config.directory / ".willow-cache" / Path(relative_path).with_suffix(".pickle")

    cached = None

    if not get_build_settings().re_cache:
        with contextlib.suppress(
            OSError, ValueError, TypeError, KeyError, AttributeError, EOFError, ImportError, pickle.UnpicklingError
        ):
            cached = read_cached_class(cache_path, root=config.directory)

    if (
        cached is not None
        and cached.schema_version == CLASS_CACHE_SCHEMA_VERSION
        and cached.parser_version == DECLARATION_PARSER_VERSION
        and cached.package_name == config.name
        and cached.source_path == relative_path
        and cached.source_hash == source_hash
        and isinstance(cached.declaration, ClassDeclaration)
        and cached.reference_only == reference_only
        and _dependencies_unchanged(cached.dependencies)
    ):
        return cached

    if reference_only:
        info(f"Parsing reference class {config.name}.{source_path.stem}")
    else:
        info(f"Parsing class {config.name}.{source_path.stem}")

    with error_context(source=source_path):
        tokenized = tokenize_source(
            source_bytes, source_path, classes_directory=config.directory / CLASSES_DIRECTORY_NAME
        )
        declaration = DeclarationParser(tokenized.tokens, references, config.name).parse_class_declaration()

    cached = CachedClass(
        config.name,
        relative_path,
        source_hash,
        declaration,
        reference_only=reference_only,
        dependencies=tokenized.dependencies,
    )

    write_cached_class(cache_path, cached, root=config.directory)
    return cached
