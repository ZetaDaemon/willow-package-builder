import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from willow_package_builder.upackage import FName, ObjectPayload

if TYPE_CHECKING:
    from uuid import UUID

    from willow_package_builder.upackage import Package


@dataclass
class GuidCachePayload(ObjectPayload):
    """Serialize package-name-to-GUID mappings for Engine.GuidCache."""

    entries: dict[FName, UUID]
    net_index: int = -1

    @override
    def serialize(self, package: Package) -> bytes:
        """Write ordinary object data followed by the native GUID map."""
        rows = sorted(self.entries.items(), key=lambda entry: entry[0])

        return (
            struct.pack("<i", self.net_index)
            + FName("None").serialize(package)
            + struct.pack("<i", len(rows))
            + b"".join(name.serialize(package) + guid.bytes_le for name, guid in rows)
        )
