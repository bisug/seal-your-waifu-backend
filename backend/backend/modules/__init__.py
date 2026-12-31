import logging
import time

StartTime = time.time()
LOGGER = logging.getLogger(__name__)


def __list_all_modules():
    from pathlib import Path

    base = Path(__file__).parent
    all_modules = []
    for py_file in sorted(base.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(base)
        all_modules.append(".".join(rel.with_suffix("").parts))
    return all_modules


ALL_MODULES = __list_all_modules()
LOGGER.info("Modules to load: %s", str(ALL_MODULES))
__all__ = ALL_MODULES + ["ALL_MODULES"]
