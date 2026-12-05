from willow_package_builder.compiler.semantics.reference_database import MAP_TYPE
from willow_package_builder.compiler.syntax.declarations import (
    MAX_FIXED_ARRAY_DIMENSION,
    TypeReference,
    VariableDeclaration,
)
from willow_package_builder.compiler.syntax.keyword import ScriptKeywords
from willow_package_builder.compiler.syntax.lexer import Token, TokenCategory
from willow_package_builder.compiler.syntax.modifiers import VariableModifier
from willow_package_builder.compiler.syntax.punctuation import Operator, Punctuation
from willow_package_builder.logging import SourceLocation
from willow_package_builder.upackage import ReferencePath

from .token_parser import TokenParser

PARAMETERIZED_TYPES = frozenset(ReferencePath(name) for name in ("array", "class", "delegate"))


class DeclarationSyntaxParser(TokenParser):
    def expect_type_close(self) -> None:
        token = self.peek()

        if token not in (Operator.GREATER, Operator.SHIFT_RIGHT, Operator.UNSIGNED_SHIFT_RIGHT):
            msg = f"Expected: {Operator.GREATER}; received: {token}"
            raise self._error(msg, token)

        self.advance()

        # Consume one closing bracket and leave the others for outer types.
        if len(token_text := str(token)) > 1:
            self.tokens.insert(
                self.position,
                Token(TokenCategory.SYMBOL, token_text[1:], token.line, token.column + 1),
            )

    def parse_type(self, *, allow_modifiers: bool = False) -> TypeReference:
        modifiers: list[VariableModifier] = []

        if allow_modifiers:
            while (modifier := self.peek_keyword_enum(VariableModifier)) is not None:
                self.advance()
                modifiers.append(modifier)

        name = self.parse_qualified_name()
        arguments: list[TypeReference] = []

        if name == MAP_TYPE and self.match(Punctuation.LEFT_BRACE):
            arguments.append(self.parse_type())
            self.expect(Punctuation.COMMA)
            arguments.append(self.parse_type())
            self.expect(Punctuation.RIGHT_BRACE)

            return TypeReference(name, tuple(arguments), tuple(modifiers))

        if name in PARAMETERIZED_TYPES and self.match(Operator.LESS):
            while True:
                arguments.append(self.parse_type(allow_modifiers=True))

                if not self.match(Punctuation.COMMA):
                    break

            self.expect_type_close()

        return TypeReference(name, tuple(arguments), tuple(modifiers))

    def parse_variable_declaration(self, *, is_local: bool = False) -> list[VariableDeclaration]:
        """Parse out a variable declaration.

        Multiple variables can be defined at once, this only parses out a single line declaration.

        local int Temporary; -> one variable
        var int First, Second; -> two variables
        """
        self.expect(ScriptKeywords.LOCAL if is_local else ScriptKeywords.VAR)

        category_tokens = None
        modifiers: list[VariableModifier] = []

        if not is_local:
            if self.peek() == Punctuation.LEFT_PAREN:
                category_tokens = self.parse_parenthesized_tokens()

            while (modifier := self.peek_keyword_enum(VariableModifier)) is not None:
                self.advance()
                modifiers.append(modifier)

        type_ref = self.parse_type()

        variables: list[VariableDeclaration] = []

        while True:
            name_token = self.expect_identifier()
            array_dimension, array_dimension_name = self.parse_array_dimension()

            variables.append(
                VariableDeclaration(
                    name_token.fname,
                    type_ref,
                    array_dimension,
                    tuple(modifiers),
                    category_tokens,
                    array_dimension_name,
                    location=SourceLocation(name_token.line, name_token.column),
                )
            )

            if not self.match(Punctuation.COMMA):
                break

        self.expect(Punctuation.SEMICOLON)
        return variables

    def parse_array_dimension(self) -> tuple[int, ReferencePath | None]:
        if not self.match(Punctuation.LEFT_BRACKET):
            return 1, None

        token = self.peek()
        dimension = 1
        dimension_name = None

        if token.category is TokenCategory.INTEGER:
            self.advance()
            dimension = int(token)

            if not 1 < dimension <= MAX_FIXED_ARRAY_DIMENSION:
                msg = (
                    "Invalid fixed-array dimension\n"
                    f"Expected: 2–{MAX_FIXED_ARRAY_DIMENSION}; received: {dimension}"
                )
                raise self._error(msg, token)

        elif token.category is TokenCategory.IDENTIFIER:
            dimension_name = self.parse_qualified_name()

        else:
            msg = f"Expected: integer or named array dimension; received: {token}"
            raise self._error(msg, token)

        self.expect(Punctuation.RIGHT_BRACKET)
        return dimension, dimension_name
