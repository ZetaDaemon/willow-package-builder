import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from willow_package_builder.logging import SourceLocation, error_context
from willow_package_builder.logging.diagnostics import ConfigError
from willow_package_builder.upackage import FName

PACKAGE_CONFIG_FILENAME = "package.toml"
CLASSES_DIRECTORY_NAME = "Classes"
OBJECTS_DIRECTORY_NAME = "Objects"


def _read_package_names(data: dict[str, Any], key: str) -> frozenset[FName]:
    """Read a list of outermost Unreal package names from configuration."""
    values = data.get(key, [])
    if not isinstance(values, list):
        msg = "Expected a list of package names"
        raise ConfigError(msg)

    names: set[FName] = set()
    for index, value in enumerate(values):
        with error_context(index=index):
            if not isinstance(value, str) or not value.strip():
                msg = "Package name must be a nonempty string"
                raise ConfigError(msg)

            if value != value.strip() or any(character in value for character in "./\\"):
                msg = "Expected an outermost package name, not a path"
                raise ConfigError(msg)

            names.add(FName(value))

    return frozenset(names)


@dataclass(frozen=True)
class PackageConfig:
    """Package configuration data."""

    directory: Path
    name: FName
    references: tuple[Path, ...]
    required: tuple[Path, ...]
    external_packages: frozenset[FName] = field(default=frozenset(), kw_only=True)
    asset_packages: frozenset[FName] = field(default=frozenset(), kw_only=True)
    asset_library: str | None = field(default=None, kw_only=True)

    @staticmethod
    def _resolve_paths(
        directory: Path, data: dict[str, Any], key: str, *, reference_paths: tuple[Path, ...] = ()
    ) -> tuple[Path, ...]:
        values = data.get(key, [])

        if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
            msg = "Expected a list of nonempty paths or package names"
            raise ConfigError(msg)

        values = cast("list[str]", values)
        resolved: list[Path] = []

        for index, value in enumerate(values):
            with error_context(index=index):
                explicit_path = Path(value).is_absolute() or "/" in value or "\\" in value or value in (".", "..")

                if key != "references" or explicit_path:
                    resolved.append((directory / value).resolve())
                    continue

                name = FName(value)
                matches = {
                    candidate.resolve()
                    for root in reference_paths
                    for candidate in root.iterdir()
                    if candidate.is_dir() and FName(candidate.name) == name
                }

                if not matches:
                    msg = f"Reference package {value!r} was not found in reference search directories"
                    raise ConfigError(msg)

                if len(matches) > 1:
                    candidates = "\n".join(str(path) for path in sorted(matches))
                    msg = f"Ambiguous reference package {value!r}\nCandidates:\n{candidates}"
                    raise ConfigError(msg)

                resolved.append(matches.pop())

        return tuple(resolved)

    @classmethod
    def load(cls, directory: Path, reference_paths: tuple[Path, ...] = ()) -> PackageConfig:
        """Load the configuration for a package directory."""
        directory = directory.resolve()
        config_path = directory / PACKAGE_CONFIG_FILENAME
        source_directories = (directory / CLASSES_DIRECTORY_NAME, directory / OBJECTS_DIRECTORY_NAME)

        for source_directory in source_directories:
            if source_directory.exists() and not source_directory.is_dir():
                msg = "Expected a directory"
                raise ConfigError(msg, context=str(source_directory))

        if not any(path.is_dir() for path in source_directories):
            msg = "Package must contain Classes or Objects"
            raise ConfigError(msg, context=str(directory))

        try:
            with config_path.open("rb") as file:
                data = tomllib.load(file)
        except tomllib.TOMLDecodeError as error:
            msg = f"Invalid package TOML\n{error.msg}"
            raise ConfigError(
                msg, location=SourceLocation(error.lineno, error.colno), context=str(config_path)
            ) from error
        except OSError as error:
            msg = f"Cannot read package configuration\n{error.strerror}"
            raise ConfigError(msg, context=str(config_path)) from error

        with error_context(source=config_path):
            name = data.get("name")

            with error_context(field="references"):
                references = cls._resolve_paths(directory, data, "references", reference_paths=reference_paths)

            with error_context(field="required"):
                required = cls._resolve_paths(directory, data, "required")

            with error_context(field="name"):
                if not isinstance(name, str) or not name.strip():
                    msg = "Package name must be a nonempty string"
                    raise ConfigError(msg)

            with error_context(field="external_packages"):
                external_packages = _read_package_names(data, "external_packages")

            with error_context(field="asset_packages"):
                asset_packages = _read_package_names(data, "asset_packages")

            with error_context(field="asset_library"):
                asset_library = data.get("asset_library")

                if asset_library is not None and (not isinstance(asset_library, str) or not asset_library.strip()):
                    msg = "Asset library must be a nonempty string"
                    raise ConfigError(msg)

                if asset_packages and asset_library is None:
                    msg = "Asset library is required when asset_packages is nonempty"
                    raise ConfigError(msg)

        return cls(
            directory=directory,
            name=FName(name),
            references=references,
            required=required,
            asset_packages=asset_packages,
            external_packages=external_packages,
            asset_library=asset_library,
        )

    def source_files(self) -> tuple[Path, ...]:
        """Get all UnrealScript source files, if Classes is present."""
        classes = self.directory / CLASSES_DIRECTORY_NAME

        if not classes.exists():
            return ()

        return tuple(sorted(classes.rglob("*.uc")))

    def output_path(self, target_directory: Path) -> Path:
        return target_directory.resolve() / f"{self.name}.upk"


def load_package_graph(
    directories: tuple[Path, ...], reference_paths: tuple[Path, ...] = ()
) -> tuple[PackageConfig, ...]:
    """Load the combined dependency graph for the requested package directories."""
    reference_paths = tuple(path.resolve() for path in reference_paths)
    for path in reference_paths:
        if not path.is_dir():
            msg = "Expected a reference search directory"
            raise ConfigError(msg, context=str(path))

    ordered: list[PackageConfig] = []
    completed: set[Path] = set()
    active: list[Path] = []
    package_names: dict[FName, Path] = {}

    def visit(package_directory: Path) -> None:
        package_directory = package_directory.resolve()

        if package_directory in active:
            cycle_start = active.index(package_directory)
            cycle = [*active[cycle_start:], package_directory]
            description = "\n".join(str(path / PACKAGE_CONFIG_FILENAME) for path in cycle)
            msg = f"Package dependency cycle\n{description}"
            raise ConfigError(msg, context=str(active[-1] / PACKAGE_CONFIG_FILENAME))

        if package_directory in completed:
            return

        config = PackageConfig.load(package_directory, reference_paths)

        name_key = config.name
        existing_directory = package_names.get(name_key)

        if existing_directory is not None and existing_directory != package_directory:
            previous = existing_directory / PACKAGE_CONFIG_FILENAME
            msg = f"Duplicate package name {config.name!r}\nFirst declared at {previous}"
            raise ConfigError(msg, context=str(package_directory / PACKAGE_CONFIG_FILENAME))

        package_names[name_key] = package_directory
        active.append(package_directory)

        try:
            for dependency in (*config.references, *config.required):
                visit(dependency)
        finally:
            active.pop()

        completed.add(package_directory)
        ordered.append(config)

    for directory in directories:
        visit(directory)
    return tuple(ordered)


def collect_build_packages(target: Path, packages: tuple[PackageConfig, ...]) -> set[Path]:
    configs = {config.directory: config for config in packages}
    build_packages: set[Path] = set()

    def visit(directory: Path) -> None:
        directory = directory.resolve()

        if directory in build_packages:
            return

        build_packages.add(directory)

        for dependency in configs[directory].required:
            visit(dependency)

    visit(target)
    return build_packages


def collect_visible_packages(config: PackageConfig, packages: tuple[PackageConfig, ...]) -> set[FName]:
    return set(_collect_visible_packages(config, packages))


@lru_cache(maxsize=256)
def _collect_visible_packages(config: PackageConfig, packages: tuple[PackageConfig, ...]) -> frozenset[FName]:
    configs = {package.directory: package for package in packages}

    visited: set[Path] = {config.directory}
    visible: set[FName] = set()

    def visit(directory: Path) -> None:
        if directory in visited:
            return

        visited.add(directory)
        dependency = configs[directory]
        visible.add(dependency.name)

        for reference in (*dependency.references, *dependency.required):
            visit(reference)

    for reference in (*config.references, *config.required):
        visit(reference)

    return frozenset(visible)
