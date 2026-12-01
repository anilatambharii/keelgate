"""What a user sees when the Rego engine's native library cannot load.

Each case runs in a child process with a stand-in ``regopy`` that fails the way the real one does,
so the test does not depend on which system libraries this machine has.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def _import_policy_with_broken_regopy(tmp_path: Path, error: str) -> str:
    (tmp_path / "regopy.py").write_text(f"raise OSError({error!r})\n", encoding="utf-8")
    env = dict(os.environ)
    # Python 3.13 colours a traceback when FORCE_COLOR is set (CI sets it); the test reads plain text
    env.pop("FORCE_COLOR", None)
    env["NO_COLOR"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tmp_path), env.get("PYTHONPATH")]))
    result = subprocess.run(
        [sys.executable, "-c", "import keelgate.policy"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert result.returncode != 0, "the import should have failed"
    return result.stderr


def test_a_missing_libatomic_says_which_package_to_install(tmp_path: Path) -> None:
    stderr = _import_policy_with_broken_regopy(
        tmp_path, "libatomic.so.1: cannot open shared object file: No such file or directory"
    )
    assert stderr.strip().splitlines()[-1].startswith("ImportError: keelgate.policy could not load")
    assert "apt-get install -y libatomic1" in stderr
    assert "libatomic.so.1: cannot open shared object file" in stderr  # the cause is kept


def test_any_other_load_error_is_left_as_it_is(tmp_path: Path) -> None:
    stderr = _import_policy_with_broken_regopy(tmp_path, "some other load failure")
    assert stderr.strip().splitlines()[-1] == "OSError: some other load failure"
    assert "libatomic1" not in stderr
