from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from willow_package_builder.builder.object_database import ObjectDatabase, ObjectRecord
from willow_package_builder.logging import ObjectDefinitionError, error_context
from willow_package_builder.package_config import PACKAGE_CONFIG_FILENAME, collect_build_packages
from willow_package_builder.upackage import CORE_PACKAGE_CLASS_PATH

if TYPE_CHECKING:
    from pathlib import Path

    from willow_package_builder.compiler.class_loading import ClassLoading
    from willow_package_builder.compiler.semantics.reference_database import ReferenceDatabase
    from willow_package_builder.package_config import PackageConfig
    from willow_package_builder.upackage import ReferencePath


@dataclass
class BuildContext:
    packages: tuple[PackageConfig, ...]
    build_packages: set[Path]
    references: ReferenceDatabase
    loader: ClassLoading
    parents: dict[ReferencePath, ReferencePath | None] = field(default_factory=dict, init=False)
    class_order: tuple[ReferencePath, ...] = field(default_factory=tuple, init=False)
    objects: ObjectDatabase = field(default_factory=ObjectDatabase, init=False)
    _required_directories: dict[Path, tuple[Path, ...]] = field(default_factory=dict, init=False)

    def refresh_class_hierarchy(self) -> None:
        """Update inheritance information after loading more declarations."""
        parents = self.references.resolve_parent_classes(self.packages)
        class_order = self.references.inheritance_order(parents)

        self.parents.clear()
        self.parents.update(parents)
        self.class_order = class_order

    def find_required_object(
        self, directory: Path, path: ReferencePath
    ) -> tuple[Path, ObjectRecord] | None:
        """Find an export belonging to a required UPK."""
        required = self._required_directories.get(directory)

        if required is None:
            dependencies = collect_build_packages(directory, self.packages)
            dependencies.discard(directory)

            required = tuple(
                config.directory for config in self.packages if config.directory in dependencies
            )
            self._required_directories[directory] = required

        found: tuple[Path, ObjectRecord] | None = None

        for dependency in required:
            record = self.objects.lookup(dependency, path)
            if record is None:
                continue

            if found is not None:
                previous_directory, previous_record = found

                # Logical packages and folders may span multiple UPKs.
                if (
                    previous_record.class_path == CORE_PACKAGE_CLASS_PATH
                    and record.class_path == CORE_PACKAGE_CLASS_PATH
                ):
                    continue

                with error_context(label=f"Object {path}"):
                    msg = (
                        "Object is exported by multiple required packages\n"
                        f"{previous_directory / PACKAGE_CONFIG_FILENAME}\n"
                        f"{dependency / PACKAGE_CONFIG_FILENAME}"
                    )
                    raise ObjectDefinitionError(msg)

            found = dependency, record

        return found

    def validate_object_inventory(
        self, directory: Path, inventory: tuple[ObjectRecord, ...]
    ) -> None:
        """Reject duplicate objects across a package and its requirements."""
        required = collect_build_packages(directory, self.packages)
        required.discard(directory)

        inventories = [
            (config.directory, self.objects.inventory(config.directory))
            for config in self.packages
            if config.directory in required
        ]
        inventories.append((directory, inventory))

        seen: dict[ReferencePath, tuple[Path, ObjectRecord]] = {}

        for owner, records in inventories:
            for record in records:
                previous = seen.get(record.path)

                if previous is not None:
                    previous_owner, previous_record = previous

                    if (
                        previous_record.class_path == CORE_PACKAGE_CLASS_PATH
                        and record.class_path == CORE_PACKAGE_CLASS_PATH
                    ):
                        continue

                    with (
                        error_context(source=owner / PACKAGE_CONFIG_FILENAME),
                        error_context(label=f"Object {record.path}"),
                    ):
                        msg = (
                            "Object is exported by multiple packages\n"
                            f"First exported by: "
                            f"{previous_owner / PACKAGE_CONFIG_FILENAME}"
                        )
                        raise ObjectDefinitionError(msg)

                seen[record.path] = owner, record
