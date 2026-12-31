"""Regression tests for the PEP 810 lazy-import migration.

These run in a subprocess so the module graph starts clean and the
``httpx`` deferral can be observed directly. Importing the three upload
modules must not pull httpx/httpcore/anyio into the process; accessing the
lazy name (which happens the first time an upload path runs) must.
"""

import subprocess
import sys
import textwrap

from backend.services import pass_payments, uploads, waifu


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
    )


def test_httpx_is_deferred_on_module_import():
    code = textwrap.dedent(
        """
        import sys
        import backend.services.uploads
        import backend.services.pass_payments
        import backend.services.waifu

        assert "httpx" not in sys.modules
        assert "httpcore" not in sys.modules
        assert "anyio" not in sys.modules
        print("deferred")
        """
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert "deferred" in result.stdout


def test_httpx_loads_on_first_use():
    code = textwrap.dedent(
        """
        import sys
        import backend.services.waifu

        assert "httpx" not in sys.modules
        # Touching the lazy name triggers the deferred load (PEP 810).
        assert backend.services.waifu.httpx is not None
        assert "httpx" in sys.modules
        print("loaded")
        """
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert "loaded" in result.stdout


def test_lazy_name_is_the_real_httpx_module():
    # The proxy must resolve to the actual httpx module, not a wrapper.
    assert waifu.httpx.__name__ == "httpx"
    assert pass_payments.httpx is waifu.httpx is uploads.httpx
