from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from willow_package_builder.builder.build_context import BuildContext
    from willow_package_builder.package_config import PackageConfig
    from willow_package_builder.upackage import FName, Package, ReferencePath


class EmissionContext(Protocol):
    @property
    def package(self) -> Package:
        """Get the package."""

    @property
    def config(self) -> PackageConfig:
        """Get the config."""

    @property
    def context(self) -> BuildContext:
        """Get the context."""

    def class_object_reference(
        self, class_path: ReferencePath, *, default_object: bool = False
    ) -> ReferencePath: ...

    def ensure_import(
        self, name: FName, outer: ReferencePath, class_package: FName, class_name: FName
    ) -> ReferencePath:
        """Ensure an object is imported."""

    def function_reference(self, function_path: ReferencePath) -> ReferencePath: ...

    def struct_reference(self, struct_path: ReferencePath) -> ReferencePath: ...
