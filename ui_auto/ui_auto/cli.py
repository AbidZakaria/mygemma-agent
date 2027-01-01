import sys

try:
    from .engine import Engine
    from .parser import ParseError
except ImportError:
    # Same fallback as ide.py - lets this run as `py cli.py` directly too.
    import os

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from ui_auto.engine import Engine
    from ui_auto.parser import ParseError


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: python -m ui_auto.cli <script.uiscript>")
        raise SystemExit(1)

    path = sys.argv[1]
    engine = Engine()
    try:
        engine.run_file(path)
    except ParseError as e:
        print(f"Parse error: {e}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
