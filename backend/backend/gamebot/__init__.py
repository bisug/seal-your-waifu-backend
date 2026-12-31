"""GameBot handler modules (loaded only by the GameBot client)."""

import logging
from pathlib import Path

LOGGER = logging.getLogger(__name__)


def _list_modules():
    base = Path(__file__).parent
    modules = []
    for py_file in sorted(base.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(base)
        modules.append(".".join(rel.with_suffix("").parts))
    return modules


GAMEBOT_MODULES = _list_modules()
LOGGER.info("GameBot modules to load: %s", str(GAMEBOT_MODULES))
__all__ = GAMEBOT_MODULES + ["GAMEBOT_MODULES"]
