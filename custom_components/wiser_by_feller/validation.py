"""Schema validation library of the running Home Assistant version.

Home Assistant validates with probatio since 2026.9. voluptuous still
resolves to it at runtime, but only probatio matches its type hints.
"""

from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 9):
    import probatio as vol
else:
    import voluptuous as vol  # type: ignore[no-redef]

__all__ = ["vol"]
