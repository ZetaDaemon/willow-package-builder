from dataclasses import dataclass
from typing import TYPE_CHECKING

from willow_package_builder.logging import error_context

from .preprocessor import Preprocessor
from .source_decoding import decode_source
from .syntax.lexer import Lexer, Token

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class TokenizedSource:
    """Tokens and included-file hashes used to produce them."""

    tokens: list[Token]
    dependencies: tuple[tuple[Path, str], ...]


def tokenize_source(data: bytes, path: Path, *, classes_directory: Path) -> TokenizedSource:
    """Decode and tokenize source, preserving its include dependencies."""
    with error_context(source=path):
        source = decode_source(data, path)

        if "`" not in source:
            return TokenizedSource(tokens=Lexer(source).tokenize(), dependencies=())

        processed = Preprocessor(path, classes_directory=classes_directory).process(source)

        return TokenizedSource(
            tokens=Lexer(processed.text, source_locations=processed.locations).tokenize(),
            dependencies=processed.dependencies,
        )
