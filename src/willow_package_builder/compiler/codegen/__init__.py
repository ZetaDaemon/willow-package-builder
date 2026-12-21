"""Public interface for UnrealScript bytecode generation."""

from ._emission_context import EmissionContext
from ._emitter import FunctionEmitter

__all__ = ["EmissionContext", "FunctionEmitter"]
