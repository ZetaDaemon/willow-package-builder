from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from willow_package_builder.logging import CompilationError, SourceLocation

from .source_decoding import decode_source

MAX_MACRO_EXPANSION_DEPTH = 64
MAX_INCLUDE_DEPTH = 64


@dataclass(frozen=True)
class MacroDefinition:
    """A macro definition and its original source location."""

    name: str
    parameters: tuple[str, ...] | None
    body: str
    source: Path
    location: SourceLocation


@dataclass(frozen=True)
class PreprocessedSource:
    """Expanded text with original character locations and an EOF location."""

    text: str
    locations: tuple[SourceLocation, ...]
    dependencies: tuple[tuple[Path, str], ...]


def _read_identifier(text: str, position: int) -> tuple[str, int]:
    """Read an identifier without consuming surrounding whitespace."""
    start = position

    if position >= len(text):
        return "", position

    if text[position] != "_" and not text[position].isalpha():
        return "", position

    position += 1
    while position < len(text):
        character = text[position]
        if character != "_" and not character.isalnum():
            break
        position += 1

    return text[start:position], position


def _source_location(text: str, position: int, *, source: Path) -> SourceLocation:
    """Locate a character in its original source file."""
    return SourceLocation(text.count("\n", 0, position) + 1, position - text.rfind("\n", 0, position), source=source)


@dataclass
class Preprocessor:
    """Expand UnrealScript preprocessor directives before tokenization."""

    source: Path
    classes_directory: Path = field(kw_only=True)

    _macros: dict[str, MacroDefinition] = field(default_factory=dict, init=False)
    _include_stack: list[Path] = field(default_factory=list, init=False)
    _dependencies: dict[Path, str] = field(default_factory=dict, init=False)

    def process(self, text: str) -> PreprocessedSource:
        """Expand a source file with fresh macros and include tracking."""
        self._macros.clear()
        self._dependencies.clear()
        self._include_stack = [self.source.resolve()]

        try:
            return self._process_source(text)
        finally:
            self._include_stack.clear()

    def _process_source(self, text: str) -> PreprocessedSource:
        """Expand the current file using the shared macro definitions."""
        source_locations: list[SourceLocation] = []
        line = 1
        column = 1

        for character in text:
            source_locations.append(SourceLocation(line, column, source=self.source))
            if character == "\n":
                line += 1
                column = 1
            else:
                column += 1

        eof_location = SourceLocation(line, column, source=self.source)

        pieces: list[str] = []
        locations: list[SourceLocation] = []
        position = 0
        quote: str | None = None

        def append_original(start: int, end: int) -> None:
            pieces.append(text[start:end])
            locations.extend(source_locations[start:end])

        while position < len(text):
            character = text[position]

            if quote is None and character == "/":
                comment_end = self._read_comment(text, position)
                if comment_end is not None:
                    append_original(position, comment_end)
                    position = comment_end
                    continue

            if quote is not None and character == "\\":
                end = min(position + 2, len(text))
                append_original(position, end)
                position = end
                continue

            if character in ("'", '"'):
                if quote is None:
                    quote = character
                elif quote == character:
                    quote = None

                append_original(position, position + 1)
                position += 1
                continue

            if quote is not None or character != "`":
                append_original(position, position + 1)
                position += 1
                continue

            name, _ = _read_identifier(text, position + 1)

            if quote is None and name == "define":
                definition, end = self._read_definition(text, position)
                self._macros[definition.name] = definition

                pieces.append("".join(item if item in "\r\n" else " " for item in text[position:end]))
                locations.extend(source_locations[position:end])
                position = end
                continue

            if name == "include":
                filename, end = self._read_include(text, position)
                included = self._process_include(text, position, filename)

                pieces.append(included.text)
                locations.extend(included.locations[:-1])

                position = end
                continue

            invocation_start = position
            expanded, position = self._expand_invocation(
                text, position, active=(), depth=0, source_text=text, invocation_start=invocation_start
            )
            pieces.append(expanded)
            locations.extend([source_locations[invocation_start]] * len(expanded))

        locations.append(eof_location)

        return PreprocessedSource(
            text="".join(pieces), locations=tuple(locations), dependencies=tuple(self._dependencies.items())
        )

    def _expand_invocation(
        self, text: str, start: int, *, active: tuple[str, ...], depth: int, source_text: str, invocation_start: int
    ) -> tuple[str, int]:
        """Expand one invocation and recursively process its replacement."""
        if depth >= MAX_MACRO_EXPANSION_DEPTH:
            msg = "Macro expansion nesting limit exceeded"
            raise self._error(source_text, invocation_start, msg)

        try:
            definition, arguments, end = self._read_invocation(text, start)
        except CompilationError as error:
            error.location = _source_location(source_text, invocation_start, source=self.source)
            raise

        if definition.name in active:
            chain = " -> ".join((*active, definition.name))
            msg = f"Recursive macro expansion: {chain}"
            raise self._error(source_text, invocation_start, msg)

        # Expand arguments before marking this macro active. This permits
        # nested calls such as `IDENTITY(`IDENTITY(Value)).
        expanded_arguments = tuple(
            self._expand_text(
                argument, active=active, depth=depth + 1, source_text=source_text, invocation_start=invocation_start
            )
            for argument in arguments
        )

        replacement = self._substitute_parameters(
            definition, expanded_arguments, source_text=source_text, invocation_start=invocation_start
        )

        expanded = self._expand_text(
            replacement,
            active=(*active, definition.name),
            depth=depth + 1,
            source_text=source_text,
            invocation_start=invocation_start,
        )
        return expanded, end

    def _expand_text(
        self,
        text: str,
        *,
        active: tuple[str, ...] = (),
        depth: int = 0,
        source_text: str | None = None,
        invocation_start: int = 0,
    ) -> str:
        """Expand macro references while preserving comments and other text."""
        pieces: list[str] = []
        position = 0
        quote: str | None = None

        while position < len(text):
            character = text[position]

            if quote is None and character == "/":
                comment_end = self._read_comment(text, position)
                if comment_end is not None:
                    pieces.append(text[position:comment_end])
                    position = comment_end
                    continue

            if quote is not None and character == "\\":
                pieces.append(text[position : position + 2])
                position += 2
                continue

            if character in ("'", '"'):
                if quote is None:
                    quote = character
                elif quote == character:
                    quote = None

                pieces.append(character)
                position += 1
                continue

            if character == "`" and quote is None:
                origin_text = text if source_text is None else source_text
                origin_start = position if source_text is None else invocation_start

                expanded, position = self._expand_invocation(
                    text, position, active=active, depth=depth, source_text=origin_text, invocation_start=origin_start
                )
                pieces.append(expanded)
                continue

            pieces.append(character)
            position += 1

        return "".join(pieces)

    def _read_arguments(self, text: str, start: int) -> tuple[tuple[str, ...], int]:
        """Read comma-separated arguments inside balanced parentheses."""
        if text[start : start + 1] != "(":
            msg = "Expected '(' before macro arguments"
            raise self._error(text, start, msg)

        closing = {"(": ")", "[": "]", "{": "}"}
        stack = [")"]
        arguments: list[str] = []
        argument_start = start + 1
        position = argument_start

        while position < len(text):
            character = text[position]

            if character == "/":
                comment_end = self._read_comment(text, position)
                if comment_end is not None:
                    position = comment_end
                    continue

            if character in ("'", '"'):
                position = self._read_quoted(text, position)
                continue

            if character in closing:
                stack.append(closing[character])
                position += 1
                continue

            if character in (")", "]", "}"):
                expected = stack[-1]
                if character != expected:
                    msg = f"Mismatched delimiter in macro arguments: expected {expected!r}, got {character!r}"
                    raise self._error(text, position, msg)

                stack.pop()
                if not stack:
                    argument = text[argument_start:position].strip()
                    if argument or arguments:
                        arguments.append(argument)

                    return tuple(arguments), position + 1

                position += 1
                continue

            if character == "," and len(stack) == 1:
                arguments.append(text[argument_start:position].strip())
                argument_start = position + 1

            position += 1

        msg = "Unterminated macro argument list"
        raise self._error(text, start, msg)

    def _process_include(self, text: str, start: int, filename: str) -> PreprocessedSource:
        """Expand an included file while sharing the current macro definitions."""

        path = self._resolve_include(text, start, filename)

        if path in self._include_stack:
            chain = " -> ".join(str(item) for item in (*self._include_stack, path))
            msg = f"Recursive include: {chain}"
            raise self._error(text, start, msg)

        if len(self._include_stack) >= MAX_INCLUDE_DEPTH:
            msg = "Include nesting limit exceeded"
            raise self._error(text, start, msg)

        try:
            data = path.read_bytes()
        except OSError as error:
            msg = f"Cannot read include file: {path}\n{error}"
            raise self._error(text, start, msg) from error

        self._dependencies[path] = sha256(data).hexdigest()
        included_text = decode_source(data, path)
        previous_source = self.source
        self.source = path
        self._include_stack.append(path)

        try:
            return self._process_source(included_text)
        finally:
            self._include_stack.pop()
            self.source = previous_source

    def _resolve_include(self, text: str, start: int, filename: str) -> Path:
        """Resolve an include filename using UnrealScript package paths."""
        path = Path(filename.replace("\\", "/"))

        path = self.classes_directory / path if len(path.parts) == 1 else self.classes_directory.parent.parent / path

        try:
            path = path.resolve()
            if not path.is_file():
                msg = f"Include file not found: {filename}\nResolved path: {path}"
                raise self._error(text, start, msg)
        except OSError as error:
            msg = f"Cannot resolve include file: {filename}\n{error}"
            raise self._error(text, start, msg) from error

        return path

    def _read_include(self, text: str, start: int) -> tuple[str, int]:
        """Read the filename and end position of an include directive."""
        position = start + len("`include")

        while position < len(text) and text[position] in " \t":
            position += 1

        if text[position : position + 1] != "(":
            msg = "Expected '(' after `include"
            raise self._error(text, start, msg)

        arguments, end = self._read_arguments(text, position)

        if len(arguments) != 1 or not arguments[0]:
            msg = "Include requires exactly one filename"
            raise self._error(text, start, msg)

        filename = arguments[0]

        if "\n" in filename or "\r" in filename:
            msg = "Include filename must be on a single line"
            raise self._error(text, start, msg)

        return filename, end

    def _read_invocation(self, text: str, start: int) -> tuple[MacroDefinition, tuple[str, ...], int]:
        """Resolve a macro invocation and read its supplied arguments."""
        if text[start : start + 1] != "`":
            msg = "Expected a backtick before a macro reference"
            raise self._error(text, start, msg)

        position = start + 1
        braced = text[position : position + 1] == "{"

        if braced:
            position += 1

        name, position = _read_identifier(text, position)
        if not name:
            msg = "Expected a macro name after the backtick"
            raise self._error(text, start, msg)

        if braced:
            if text[position : position + 1] != "}":
                msg = f"Expected '}}' after macro name {name}"
                raise self._error(text, position, msg)

            position += 1

        definition = self._macros.get(name)
        if definition is None:
            msg = f"Unknown macro {name}"
            raise self._error(text, start, msg)

        arguments: tuple[str, ...] = ()

        if definition.parameters is not None:
            if text[position : position + 1] != "(":
                msg = f"Macro {name} requires an argument list"
                raise self._error(text, start, msg)

            arguments, position = self._read_arguments(text, position)

        return definition, arguments, position

    def _substitute_parameters(
        self, definition: MacroDefinition, arguments: tuple[str, ...], *, source_text: str, invocation_start: int
    ) -> str:
        """Substitute explicit parameter references in a macro body."""
        parameters = definition.parameters or ()

        if len(arguments) != len(parameters):
            msg = f"Macro {definition.name} expects {len(parameters)} arguments, got {len(arguments)}"
            raise self._error(source_text, invocation_start, msg)

        bindings = dict(zip(parameters, arguments, strict=True))
        body = definition.body
        pieces: list[str] = []
        position = 0
        quote: str | None = None

        while position < len(body):
            character = body[position]

            if quote is None and character == "/":
                comment_end = self._read_comment(body, position)
                if comment_end is not None:
                    pieces.append(body[position:comment_end])
                    position = comment_end
                    continue

            if quote is not None and character == "\\":
                pieces.append(body[position : position + 2])
                position += 2
                continue

            if character in ("'", '"'):
                if quote is None:
                    quote = character
                elif quote == character:
                    quote = None

                pieces.append(character)
                position += 1
                continue

            if character != "`":
                pieces.append(character)
                position += 1
                continue

            reference_start = position
            position += 1
            braced = position < len(body) and body[position] == "{"

            if braced:
                position += 1

            name, end = _read_identifier(body, position)

            if not name:
                pieces.append("`")
                position = reference_start + 1
                continue

            position = end

            if braced:
                if position >= len(body) or body[position] != "}":
                    msg = f"Malformed braced reference in macro {definition.name}"
                    raise self._error(source_text, invocation_start, msg)

                position += 1

            replacement = bindings.get(name)
            if replacement is None:
                pieces.append(body[reference_start:position])
            else:
                pieces.append(replacement)

        return "".join(pieces)

    def _read_definition(self, text: str, start: int) -> tuple[MacroDefinition, int]:
        """Read a definition beginning at its backtick."""

        def error(message: str) -> CompilationError:
            return self._error(text, start, message)

        pieces: list[str] = []
        position = start

        while True:
            newline = text.find("\n", position)
            end = len(text) if newline == -1 else newline

            # Exclude CR in a CRLF line ending.
            content_end = end
            if newline != -1 and content_end > position:  # noqa: SIM102
                if text[content_end - 1] == "\r":
                    content_end -= 1

            continued = content_end > position and text[content_end - 1] == "\\"

            if continued:
                if newline == -1 or newline + 1 >= len(text):
                    msg = "Unterminated macro continuation"
                    raise error(msg)

                pieces.append(text[position : content_end - 1])
                position = newline + 1
                continue

            pieces.append(text[position:content_end])
            next_position = len(text) if newline == -1 else newline + 1
            break

        definition = "".join(pieces)
        directive = "`define"

        if (
            not definition.startswith(directive)
            or len(definition) == len(directive)
            or definition[len(directive)] not in " \t"
        ):
            msg = "Expected a macro definition"
            raise error(msg)

        position = len(directive)
        while position < len(definition) and definition[position] in " \t":
            position += 1

        name, position = _read_identifier(definition, position)
        if not name:
            msg = "Macro definition requires a name"
            raise error(msg)

        parameters: tuple[str, ...] | None = None

        if position < len(definition) and definition[position] == "(":
            closing = definition.find(")", position + 1)
            if closing == -1:
                msg = f"Unterminated parameter list for macro {name}"
                raise error(msg)

            parameter_text = definition[position + 1 : closing].strip()
            names = [] if not parameter_text else [item.strip() for item in parameter_text.split(",")]

            for parameter in names:
                parsed, end = _read_identifier(parameter, 0)
                if not parsed or end != len(parameter):
                    msg = f"Invalid parameter {parameter!r} in macro {name}"
                    raise error(msg)

            if len(set(names)) != len(names):
                msg = f"Duplicate parameter in macro {name}"
                raise error(msg)

            parameters = tuple(names)
            position = closing + 1

        body = definition[position:].lstrip(" \t")

        return (
            MacroDefinition(
                name=name,
                parameters=parameters,
                body=body,
                source=self.source,
                location=_source_location(text, start, source=self.source),
            ),
            next_position,
        )

    def _error(self, text: str, position: int, message: str) -> CompilationError:
        return CompilationError(
            message, location=_source_location(text, position, source=self.source), context=str(self.source)
        )

    def _read_quoted(self, text: str, start: int) -> int:
        """Return the position after a quoted literal."""
        quote = text[start]
        position = start + 1

        while position < len(text):
            character = text[position]

            if character == "\\":
                position += 2
                continue

            if character == quote:
                return position + 1

            position += 1

        msg = "Unterminated quoted literal"
        raise self._error(text, start, msg)

    def _read_comment(self, text: str, start: int) -> int | None:
        """Return the position after a comment, or None if none starts here."""
        if text.startswith("//", start):
            newline = text.find("\n", start + 2)
            return len(text) if newline == -1 else newline

        if not text.startswith("/*", start):
            return None

        position = start + 2
        depth = 1

        while position < len(text):
            if text.startswith("/*", position):
                depth += 1
                position += 2
            elif text.startswith("*/", position):
                depth -= 1
                position += 2

                if depth == 0:
                    return position
            else:
                position += 1

        msg = "Unterminated block comment"
        raise self._error(text, start, msg)
