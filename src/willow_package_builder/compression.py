import struct

import lzokay

_COMPRESSION_BLOCK_SIZE = 0x20000
COMPRESSION_CHUNK_SIZE = 0x100000


def compress_chunk(data: bytes, *, signature: int) -> bytes:
    """Encode one Unreal compression chunk using independent LZO blocks.

    Write the chunk signature, block size, aggregate sizes, per-block sizes,
    and compressed block data. Package-level offsets belong in the UPK summary.
    """
    if not data:
        msg = "Cannot compress an empty chunk"
        raise ValueError(msg)

    compressed_blocks: list[bytes] = []
    block_sizes: list[tuple[int, int]] = []

    for offset in range(0, len(data), _COMPRESSION_BLOCK_SIZE):
        block = data[offset : offset + _COMPRESSION_BLOCK_SIZE]
        compressed = lzokay.compress(block)

        compressed_blocks.append(compressed)
        block_sizes.append((len(compressed), len(block)))

    compressed_size = sum(size for size, _ in block_sizes)

    header = struct.pack("<Iiii", signature, _COMPRESSION_BLOCK_SIZE, compressed_size, len(data))
    size_table = b"".join(
        struct.pack("<ii", compressed_size, uncompressed_size) for compressed_size, uncompressed_size in block_sizes
    )

    return header + size_table + b"".join(compressed_blocks)
