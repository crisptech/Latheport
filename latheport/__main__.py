"""python -m latheport: no arguments (or --gui) opens the window, a Markdown file alone opens it in the Markdown
window (what a double-click runs from source: defaults.command), anything else is the CLI."""

import os
import sys


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 1 and not args[0].startswith("-") and os.path.isfile(args[0]):
        from .mdfile import is_markdown
        if is_markdown(args[0]):  # straight to the one running Latheport: the CLI's imports aren't needed
            from .instance import MARKDOWN_MARKER
            from .instance import main as gui_main
            return gui_main([MARKDOWN_MARKER, args[0]])
    if not args or args[0] == "--gui":
        from .instance import (
            main as gui_main,  # hands files to an open window before loading it
        )
        return gui_main(args[1:] if args else [])
    from .cli import main as cli_main
    return cli_main(args)


if __name__ == "__main__":
    sys.exit(main())
