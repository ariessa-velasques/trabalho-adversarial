"""Entrada de compatibilidade; o console script aponta para controllers.cli."""

from controllers.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
