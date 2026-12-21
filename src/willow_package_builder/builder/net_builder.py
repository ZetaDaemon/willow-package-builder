from dataclasses import dataclass, field
from uuid import UUID, uuid4

from willow_package_builder.logging import ConfigError, ObjectDefinitionError, error_context
from willow_package_builder.package_config import PACKAGE_CONFIG_FILENAME
from willow_package_builder.payloads.guid_cache_payload import GuidCachePayload
from willow_package_builder.properties.value_serializer import ValueSerializer
from willow_package_builder.upackage import CORE_PACKAGE_CLASS_PATH, FName, ObjectFlags, ReferencePath, UObject

from .build_component import BuildComponent

_ASSET_CLASSES = (
    ReferencePath("WillowGame.WeaponTypeDefinition"),
    ReferencePath("WillowGame.WeaponPartDefinition"),
    ReferencePath("WillowGame.ItemDefinition"),
    ReferencePath("WillowGame.ItemPartDefinition"),
    ReferencePath("Engine.ManufacturerDefinition"),
    ReferencePath("WillowGame.InventoryBalanceDefinition"),
)


@dataclass(frozen=True)
class NetExport:
    """An export's object, full logical path, class, and source ownership."""

    obj: UObject
    path: ReferencePath
    class_path: ReferencePath
    is_source: bool


@dataclass
class NetBuilder(BuildComponent):
    """Prepare package networking metadata and asset registration manifests."""

    _source_guids: dict[FName, UUID] = field(default_factory=dict, init=False, repr=False)

    def collect_exports(self) -> tuple[NetExport, ...]:
        """Classify every current export by its outermost logical package.

        Use fully qualified paths rather than raw export references, since
        class exports may have the physical UPK as their implicit outer.
        Return records in deterministic, case-insensitive path order.
        """
        external = self.context.external_package_names(self.config)
        serializer = ValueSerializer(self.package, self.context)
        exports: list[NetExport] = []

        for obj in self.package.iter_exports():
            path = ReferencePath(self.package.object_path(obj))
            exports.append(
                NetExport(
                    obj=obj,
                    path=path,
                    class_path=serializer.object_class_path(obj),
                    is_source=path.base not in external,
                )
            )

        return tuple(sorted(exports, key=lambda export: str(export.path).casefold()))

    def _is_asset(self, export: NetExport) -> bool:
        """Identify inventory assets while excluding class defaults and GUID caches."""
        if isinstance(export.obj.payload, GuidCachePayload):
            return False

        if export.obj.flags & ObjectFlags.CLASS_DEFAULT_OBJECT:
            return False

        references = self.context.references
        return any(
            base in references.classes and references.is_subclass(export.class_path, base, self.context.parents)
            for base in _ASSET_CLASSES
        )

    def asset_exports(self, exports: tuple[NetExport, ...]) -> tuple[NetExport, ...]:
        """Select inventory assets requiring Coop Lib asset registration.

        Include custom subclasses and assets from both owned and external
        packages, regardless of whether their network indices are baked.
        """
        return tuple(export for export in exports if self._is_asset(export))

    def asset_package_names(self, exports: tuple[NetExport, ...]) -> tuple[str, ...]:
        """Return explicitly selected roots for the custom asset library.

        Require each selected root to exist in this UPK and be owned by it.
        Other roots retain their existing asset-library assignment.
        """
        roots = {export.path.base for export in exports}
        owned = {export.path.base for export in exports if export.is_source}

        for name in sorted(self.config.asset_packages):
            with (
                error_context(source=self.config.directory / PACKAGE_CONFIG_FILENAME),
                error_context(field="asset_packages"),
            ):
                if name not in roots:
                    msg = f"Asset package {name} is not exported by this UPK"
                    raise ConfigError(msg)

                if name not in owned:
                    msg = f"Cannot assign external package {name} to this asset library"
                    raise ConfigError(msg)

        return tuple(str(name) for name in sorted(self.config.asset_packages))

    def manifest(self) -> dict[str, object]:
        """Describe exports requiring Coop Lib registration.

        Queue external exports for runtime network indexing and include inventory
        assets from all roots for asset registration. Class defaults are excluded
        from the asset library.
        """
        exports = self.collect_exports()
        assets = self.asset_exports(exports)
        asset_paths = {asset.path for asset in assets}

        needs_netsync = [
            str(export.path)
            for export in exports
            if not isinstance(export.obj.payload, GuidCachePayload)
            and (not export.is_source or export.path in asset_paths)
        ]

        return {
            "needs_netsync": needs_netsync,
            "asset_packages": list(self.asset_package_names(exports)),
            "asset_library": self.config.asset_library,
        }

    def prepare_source_packages(self, exports: tuple[NetExport, ...]) -> None:
        """Assign GUID metadata to owned roots without modifying external roots.

        Reuse the physical UPK's GUID for its implicit root. Give other owned
        roots independent GUIDs, retaining them for the remainder of this build.
        """
        self.asset_package_names(exports)
        roots = {export.path.base for export in exports if export.is_source}

        for root in sorted(roots):
            if root not in self._source_guids:
                self._source_guids[root] = self.package.guid if root == self.package.name else uuid4()

        for export in exports:
            if export.is_source and export.path.outer is None and export.class_path == CORE_PACKAGE_CLASS_PATH:
                export.obj.package_guid = self._source_guids[export.path.base]
                export.obj.package_flags = self.package.flags

    def build_guid_cache(self, class_reference: ReferencePath) -> UObject | None:
        """Export a GUID cache containing the roots owned by this UPK.

        Return the generated cache so the package builder can retain it
        through the loader manifest. Packages without owned roots need no cache.
        """
        if not self._source_guids:
            return None

        cache_name = FName("__WPB_GuidCache")
        cache_path = ReferencePath(cache_name)

        for obj in self.package.iter_exports():
            if obj.reference() != cache_path:
                continue

            with error_context(
                source=obj.source or self.config.directory / PACKAGE_CONFIG_FILENAME, location=obj.source_location
            ):
                msg = f"Object name {cache_name} is reserved for the generated GUID cache\nRename the existing object"
                raise ObjectDefinitionError(msg)

        cache = UObject(
            name=cache_name,
            flags=ObjectFlags.PUBLIC_EXPORT,
            object_class=class_reference,
            payload=GuidCachePayload(entries=dict(self._source_guids)),
            source=self.config.directory / PACKAGE_CONFIG_FILENAME,
        )
        self.package.add_export(cache)
        return cache

    def assign_net_indices(self, exports: tuple[NetExport, ...]) -> None:
        """Assign package-local indices and generation counts to owned exports.

        Exclude outermost package objects. Leave external
        exports untouched. Number each owned root independently using the
        deterministic export ordering.
        """
        counts: dict[FName, int] = {}

        for export in exports:
            if not export.is_source:
                continue

            if export.path.outer is None and export.class_path == CORE_PACKAGE_CLASS_PATH:
                continue

            payload = export.obj.payload
            if payload is None:
                with (
                    error_context(
                        source=export.obj.source or self.config.directory / PACKAGE_CONFIG_FILENAME,
                        location=export.obj.source_location,
                    ),
                    error_context(label=f"Object {export.path}"),
                ):
                    msg = "Cannot assign a network index to an object without a payload"
                    raise ObjectDefinitionError(msg)

            root = export.path.base
            index = counts.get(root, 0)
            payload.net_index = index
            counts[root] = index + 1

        self.package.net_object_count = counts.get(self.package.name, 0)

        for export in exports:
            if export.is_source and export.path.outer is None and export.class_path == CORE_PACKAGE_CLASS_PATH:
                export.obj.generation_net_object_counts = (counts.get(export.path.base, 0),)
