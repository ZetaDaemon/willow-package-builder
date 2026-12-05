from functools import cache

from willow_package_builder.compiler.syntax.keyword import Keyword, KeywordEnum
from willow_package_builder.compiler.syntax.lexer import Token, TokenCategory
from willow_package_builder.compiler.syntax.punctuation import Operator, Punctuation
from willow_package_builder.logging import CompilationError, SourceLocation, error_context
from willow_package_builder.upackage import ReferencePath


@cache
def keyword_enum_members[E: KeywordEnum](enum_type: type[E]) -> dict[Keyword, E]:
    return {member: member for member in enum_type}


def _token_error(token: Token, message: str) -> CompilationError:
    """Capture the offending token's original source position."""
    with error_context(location=SourceLocation(token.line, token.column)):
        return CompilationError(message)


class TokenParser:
    tokens: list[Token]
    position: int = 0

    def __init__(self, tokens: list[Token]) -> None:
        """Construct a token parser for a list of tokens."""
        if not tokens or tokens[-1].category is not TokenCategory.EOF:
            msg = "Token stream must end with EOF"
            raise ValueError(msg)

        self.tokens = list(tokens)
        self.position = 0

    def peek(self, offset: int = 0) -> Token:
        """Get the offset token from the current position."""
        index = min(self.position + offset, len(self.tokens) - 1)
        return self.tokens[index]

    def _error(self, message: str, token: Token | None = None) -> CompilationError:
        """Create an error at a supplied token or the current token."""
        return _token_error(self.peek() if token is None else token, message)

    def peek_keyword_enum[E: KeywordEnum](self, enum_type: type[E], offset: int = 0) -> E | None:
        keyword = self.peek(offset).keyword
        if keyword is None:
            return None

        return keyword_enum_members(enum_type).get(keyword)

    def advance(self) -> Token:
        """Move to the next token."""
        token = self.peek()

        if token.category is not TokenCategory.EOF:
            self.position += 1

        return token

    def match(self, text: Keyword | Punctuation | Operator) -> bool:
        """Check the next token."""
        token = self.peek()

        if token != text:
            return False

        self.advance()
        return True

    def expect(self, text: Keyword | Punctuation | Operator) -> Token:
        """Peek at the next token and match. Throws a CompilationError if it does not match."""
        token = self.peek()

        if not self.match(text):
            msg = f"Expected: {text}; received: {token}"
            raise _token_error(token, msg)

        return token

    def expect_identifier(self) -> Token:
        """Peek at the next token and check for an identifier. Throws a CompilationError if not."""
        token = self.peek()

        if token.category is not TokenCategory.IDENTIFIER:
            msg = f"Expected: identifier; received: {token}"
            raise _token_error(token, msg)

        return self.advance()

    def parse_qualified_name(self) -> ReferencePath:
        """Parse a reference path from the next token."""
        path = ReferencePath(self.expect_identifier().fname)

        while self.match(Punctuation.DOT):
            path += self.expect_identifier().fname

        return path

    def parse_integer(self) -> int:
        token = self.peek()

        if token.category is not TokenCategory.INTEGER:
            msg = f"Expected: integer; received: {token}"
            raise _token_error(token, msg)

        self.advance()
        base = 16 if str(token).lower().startswith("0x") else 10
        return int(str(token), base)

    def parse_parenthesized_tokens(self) -> tuple[Token, ...]:
        opening = self.expect(Punctuation.LEFT_PAREN)
        tokens: list[Token] = []
        depth = 1

        while depth:
            token = self.advance()

            if token.category is TokenCategory.EOF:
                msg = "Unterminated parentheses"
                raise _token_error(opening, msg)

            if token.category is TokenCategory.SYMBOL:
                if token == Punctuation.LEFT_PAREN:
                    depth += 1
                elif token == Punctuation.RIGHT_PAREN:
                    depth -= 1

            if depth:
                tokens.append(token)

        return tuple(tokens)

    def parse_braced_tokens(self) -> tuple[Token, ...]:
        opening = self.expect(Punctuation.LEFT_BRACE)
        tokens: list[Token] = []
        depth = 1

        while depth:
            token = self.advance()

            if token.category is TokenCategory.EOF:
                msg = "Unterminated block"
                raise _token_error(opening, msg)

            if token.category is TokenCategory.SYMBOL:
                if token == Punctuation.LEFT_BRACE:
                    depth += 1
                elif token == Punctuation.RIGHT_BRACE:
                    depth -= 1

            if depth:
                tokens.append(token)

        return tuple(tokens)

    def peek_keyword(self, offset: int = 0) -> Keyword | None:
        """Read an identifier as a keyword without consuming it."""
        return self.peek(offset).keyword
