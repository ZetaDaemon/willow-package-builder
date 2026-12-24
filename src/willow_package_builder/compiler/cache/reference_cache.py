from typing import TYPE_CHECKING

from willow_package_builder.compiler.class_loader import ClassLoader
from willow_package_builder.compiler.semantics.reference_database import ReferenceDatabase
from willow_package_builder.logging import info
from willow_package_builder.package_config import load_package_graph

if TYPE_CHECKING:
    from pathlib import Path


def cache_reference_packages(directories: tuple[Path, ...], reference_paths: tuple[Path, ...] = ()) -> int:
    """Populate declaration caches without constructing packages.

    Treat all selected packages and their dependencies as references.
    Reuse valid caches unless the active build settings request re-caching.
    Require an active logger and build settings.
    """
    directories = tuple(directory.resolve() for directory in directories)
    packages = load_package_graph(directories, reference_paths)

    references = ReferenceDatabase(reference_packages=frozenset(config.name for config in packages))
    loader = ClassLoader(packages, references)
    loader.load_declarations()

    count = len(references.classes)
    info(f"Prepared reference caches for {count} class declarations")
    return count
