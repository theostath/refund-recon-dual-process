"""Hides this shell's settings from all tests, before any test module is imported.

Each folder's own fixtures do so again for its processes. But some modules read the settings while
they are imported, which is earlier than any fixture.
"""

import os

SETTINGS_PREFIXES = (
    "BUDGET_USD",
    "LANGFUSE_",
    "LIMITS",
    "MODEL_MODE",
    "OPENROUTER_",
    "PROMPT_VERSION",
    "RECON_",
    "SYSTEM1",
    "SYSTEM2",
    "THRESHOLDS",
    "TYPESAFE_",
)

for _name in list(os.environ):
    if _name.upper().startswith(SETTINGS_PREFIXES):
        del os.environ[_name]
