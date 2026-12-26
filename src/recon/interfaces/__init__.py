"""Outside interfaces, one module each; every module in this package is loaded automatically."""

from types import ModuleType

from recon.domain import load_modules


def load_interfaces() -> tuple[ModuleType, ...]:
    """Import every module here and return, by name, those that define a callable `mount`."""
    return tuple(
        module
        for module in load_modules(__name__, __path__)
        if callable(getattr(module, "mount", None))
    )
