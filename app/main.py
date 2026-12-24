"""Linux Download Manager — entry point.

    python main.py                 open the main window
    python main.py --background    start in the notification area (used by autostart and the native host)
"""
import os
import sys
import traceback


def _setup_io():
    # pythonw / windowed builds have no console: keep writes from failing and log crashes to a file.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    from mcdm import paths
    log = paths.data_dir() / "error.log"

    def hook(exc_type, exc, tb):
        try:
            with open(log, "a", encoding="utf-8") as f:
                f.write("".join(traceback.format_exception(exc_type, exc, tb)) + "\n")
        except OSError:
            pass
        sys.__excepthook__(exc_type, exc, tb)
    sys.excepthook = hook


def _setup_tls():
    # Use the Windows certificate store (corporate proxies, antivirus HTTPS scanning) instead of certifi only.
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from mcdm import migrate
        migrate.run()   # old "MC Download Manager" folders → new name; before anything creates the data folder
    except Exception:
        pass
    _setup_io()
    _setup_tls()
    from mcdm.app import run
    sys.exit(run(sys.argv))
