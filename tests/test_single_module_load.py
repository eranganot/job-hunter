"""2026-12-01 (launch day): every signup sent the admin TWO Telegram alerts.

Railway runs `python app.py`, so the running module is `__main__`. device.py does
`import app` inside a function; Python does not treat `__main__` as `app`, so that
import executed the whole file again as a second module and registered
`@auth.on_user_created` a second time. The suite never saw it because tests
always import `app` by name - so this test loads it the way production does."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_PROBE = textwrap.dedent("""
    import sys, types
    sys.path.insert(0, %(repo)r)
    src = open(%(app)r, encoding="utf-8").read()
    # The module body only: the server start-up block at the end is not under test.
    body = src[:src.rindex('\\nif __name__ == "__main__":')]
    main = types.ModuleType("__main__")
    main.__file__ = %(app)r
    sys.modules["__main__"] = main
    exec(compile(body, %(app)r, "exec"), main.__dict__)

    import auth
    before = len(auth._user_created_hooks)
    import device  # noqa: F401 - the module whose lazy `import app` re-ran the file
    import app      # what device.py:_profile does at request time
    print("SAME", app is main)
    print("HOOKS", before, len(auth._user_created_hooks))
""")


def test_import_app_returns_the_running_main_module(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DATABASE_URL", "DB_BACKEND", "JH_SENTRY"))}
    env.update({"DATABASE_PATH": str(tmp_path / "jobs.db"),
                "UPLOADS_DIR": str(tmp_path / "uploads"),
                "JH_SESSION_SECRET": "test"})
    probe = _PROBE % {"repo": str(REPO), "app": str(REPO / "app.py")}
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(tmp_path), env=env,
                         capture_output=True, text=True, timeout=120)
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith(("SAME", "HOOKS"))]
    assert out.returncode == 0, out.stderr[-2000:]
    assert "SAME True" in lines, lines
    assert "HOOKS 1 1" in lines, lines    # one signup -> one alert
