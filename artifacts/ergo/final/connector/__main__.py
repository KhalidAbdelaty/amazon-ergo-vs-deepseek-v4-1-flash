"""Allow ``python -m connector``."""

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())