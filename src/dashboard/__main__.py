"""``python -m src.dashboard``: http://localhost:8000. Binds 127.0.0.1 locally and 0.0.0.0 only inside Docker."""

from pathlib import Path

from src.dashboard import create_app

PORT = 8000


def host() -> str:
    """Docker publishes the port, so only inside a container does the server listen on every interface."""
    return "0.0.0.0" if Path("/.dockerenv").exists() else "127.0.0.1"


if __name__ == "__main__":
    create_app().run(host=host(), port=PORT, debug=False, threaded=True)
