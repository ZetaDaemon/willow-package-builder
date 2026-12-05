import sys
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import KW_ONLY, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, TextIO, overload

from willow_package_builder.build_settings import get_build_settings

from . import SourceLocation
from .diagnostics import (
    CompilationError,
    ErrorContextFrame,
    PackageBuilderError,
    WarningAction,
    WarningCode,
    _error_context_stack,
    _format_context_frames,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


class LogPrefix(StrEnum):
    INFO = " [INFO]"
    WARN = " [WARN]"
    ERROR = "[ERROR]"


@dataclass
class Logger:
    log_file: Path

    _: KW_ONLY

    warning_actions: dict[WarningCode, WarningAction] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.log_file.exists():
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            self.log_file.open("x").close()
        if not self.log_file.is_file():
            msg = f"{self.log_file} exists and is not a file."
            raise RuntimeError(msg)

        self.log_file.open("w").close()

    def _log_to_file(self, message: str, prefix: LogPrefix) -> None:
        local_now = datetime.now().astimezone()
        timestamp = local_now.strftime("%Y-%m-%d %H:%M:%S.%f")
        with self.log_file.open("a", encoding="utf-8") as file:
            for line in message.splitlines() or [""]:
                print(f"{timestamp}  {prefix} {line}", file=file)

    def _log(self, message: str, console_out: TextIO, file_prefix: LogPrefix) -> None:
        if not get_build_settings().silent_console:
            print(message, file=console_out)
        self._log_to_file(message, file_prefix)

    @overload
    def warning(self, code: WarningCode, message: str) -> None: ...
    @overload
    def warning(
        self, code: WarningCode, message: str, source: Path, line: int, column: int
    ) -> None: ...
    def warning(
        self,
        code: WarningCode,
        message: str,
        source: Path | None = None,
        line: int = 0,
        column: int = 0,
    ) -> None:
        action = self.warning_actions.get(code, WarningAction.WARN)
        if action is WarningAction.IGNORE:
            return

        frames = _error_context_stack.get()
        if source is not None:
            location = SourceLocation(line, column) if line > 0 and column > 0 else None
            frames = (*frames, ErrorContextFrame(source=source, location=location))

        if action is WarningAction.ERROR:
            msg = f"[{code.value}]\n{message}"
            raise CompilationError(msg, frames=frames)

        lines = _format_context_frames(frames)
        lines.append(f"warning [{code.value}]: {message}")
        self._log("\n".join(lines), sys.stderr, LogPrefix.WARN)

    def info(self, message: str) -> None:
        self._log(message, sys.stdout, LogPrefix.INFO)

    @contextmanager
    def catch_errors_and_warnings(self) -> Generator[None]:
        token = _active_logger.set(self)

        try:
            yield
        except PackageBuilderError as error:
            self._log(f"{type(error).__name__}: {error}", sys.stderr, LogPrefix.ERROR)
            if get_build_settings().debug:
                self._log_to_file(traceback.format_exc(), LogPrefix.ERROR)
                raise
            raise SystemExit(1) from None
        except Exception:
            self._log_to_file(traceback.format_exc(), LogPrefix.ERROR)
            raise
        finally:
            _active_logger.reset(token)


_active_logger: ContextVar[Logger | None] = ContextVar("active_logger", default=None)


@overload
def warn(code: WarningCode, message: str) -> None: ...
@overload
def warn(code: WarningCode, message: str, source: Path, line: int, column: int) -> None: ...
def warn(
    code: WarningCode, message: str, source: Path | None = None, line: int = 0, column: int = 0
) -> None:
    logger = _active_logger.get()
    if logger is None:
        msg = "No compiler logger is active."
        raise RuntimeError(msg)

    if source is None:
        logger.warning(code, message)
    else:
        logger.warning(code, message, source, line, column)


def info(message: str):
    logger = _active_logger.get()
    if logger is None:
        msg = "No compiler logger is active."
        raise RuntimeError(msg)

    logger.info(message)
