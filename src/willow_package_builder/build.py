import json
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .build_fingerprints import builder_code_fingerprint, package_build_fingerprints
from .build_settings import BuildSettings, get_build_settings, select_build_settings
from .builder.build_context import BuildContext
from .builder.object_cache import read_object_inventory, write_object_inventory
from .builder.package_builder import PackageBuilder
from .compiler.class_loader import ClassLoader
from .compiler.semantics.reference_database import ReferenceDatabase
from .games import get_game
from .handlers.registry import configure_class_handlers
from .logging import Logger, WarningAction, WarningCode, error_context, info
from .package_config import collect_build_packages, load_package_graph

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["build_package"]


def prepare_build(target_directories: tuple[Path, ...], reference_paths: tuple[Path, ...] = ()) -> BuildContext:
    """Prepare shared declarations and dependencies for all requested targets."""
    target_directories = tuple(directory.resolve() for directory in target_directories)

    packages = load_package_graph(target_directories, reference_paths)
    build_packages: set[Path] = set()

    for directory in target_directories:
        build_packages.update(collect_build_packages(directory, packages))

    references = ReferenceDatabase(
        reference_packages=frozenset(config.name for config in packages if config.directory not in build_packages)
    )
    loader = ClassLoader(packages, references)

    loader.load_declarations()

    context = BuildContext(packages, build_packages, references, loader)
    context.refresh_class_hierarchy()
    info(f"Resolved hierarchy for {len(context.class_order)} classes")

    loader.resolve_dimensions(context.class_order)

    return context


def build_package(
    target_directory: str | Path | Sequence[str | Path],
    output_directory: str | Path | None = None,
    warning_actions: Mapping[WarningCode, WarningAction] | None = None,
    reference_paths: tuple[Path, ...] = (),
    *,
    settings: BuildSettings | None = None,
) -> tuple[Path, ...]:
    """Build one or more target packages and their shared requirements.

    Build each package once. Without an explicit output directory, write all
    outputs beside the first target directory.
    """
    if settings is None:
        settings = BuildSettings()

    targets = (target_directory,) if isinstance(target_directory, (str, Path)) else target_directory
    target_directories = tuple(dict.fromkeys(Path(directory).resolve() for directory in targets))

    if not target_directories:
        msg = "At least one target package directory is required"
        raise ValueError(msg)

    target_parent = target_directories[0].parent
    output_directory = target_parent if output_directory is None else Path(output_directory).resolve()

    logger = Logger(
        target_parent / "willow-package-builder.log",
        warning_actions={} if warning_actions is None else dict(warning_actions),
    )

    with select_build_settings(settings), logger.catch_errors_and_warnings():
        context = prepare_build(target_directories, reference_paths)
        configure_class_handlers(context.packages)
        fingerprints = package_build_fingerprints(
            context.packages,
            target=get_game().TARGET.value,
            builder_identity=json.dumps(
                {
                    "code": builder_code_fingerprint(),
                    "warnings": {code.value: action.value for code, action in (warning_actions or {}).items()},
                    "allow_unknown_internal_references": (get_build_settings().allow_unknown_internal_references),
                    "compress": get_build_settings().compress,
                },
                sort_keys=True,
            ),
            include_dependencies=context.loader.include_dependencies,
        )
        outputs: list[Path] = []

        for config in context.packages:
            if config.directory not in context.build_packages:
                continue

            output_path = config.output_path(output_directory)
            manifest_path = output_path.with_suffix(".manifest.json")
            size_path = output_path.with_suffix(".upk.uncompressed_size")
            output_key = sha256(str(output_path).encode("utf-8")).hexdigest()
            stamp_path = config.directory / ".willow-cache" / "builds" / f"{output_key}.fingerprint"
            inventory_path = stamp_path.with_suffix(".objects.json")
            fingerprint = fingerprints[config.directory]

            if (
                not get_build_settings().force
                and output_path.is_file()
                and manifest_path.is_file()
                and not size_path.exists()
            ):
                try:
                    previous_fingerprint = stamp_path.read_text(encoding="utf-8").strip()
                except OSError, UnicodeError:
                    previous_fingerprint = None

                if previous_fingerprint == fingerprint:
                    inventory = read_object_inventory(inventory_path, fingerprint)
                    if inventory is not None:
                        context.validate_object_inventory(config.directory, inventory)
                        context.objects.register_package(config.directory, inventory)
                        info(f"Skipping {config.name}, package is up to date")
                        outputs.append(output_path)
                        continue

            with error_context(label=f"Building package {config.name}"):
                builder = PackageBuilder(context, config)
                package = builder.build()
                inventory = builder.object_inventory()
                context.validate_object_inventory(config.directory, inventory)

                data = package.serialize(compress=get_build_settings().compress)

            output_path.parent.mkdir(parents=True, exist_ok=True)
            stamp_path.unlink(missing_ok=True)
            output_path.write_bytes(data)

            size_path.unlink(missing_ok=True)

            outputs.append(output_path)
            info(f"Wrote {config.name} to {output_path}")

            manifest_path.write_text(
                json.dumps(builder.manifest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            stamp_path.parent.mkdir(parents=True, exist_ok=True)
            write_object_inventory(inventory_path, fingerprint, inventory)
            context.objects.register_package(config.directory, inventory)
            stamp_path.write_text(f"{fingerprint}\n", encoding="utf-8")

    return tuple(outputs)
