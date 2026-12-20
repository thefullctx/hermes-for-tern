import sys

# Wrappers installed by 0.1.4 and earlier start this without `-P`, which puts the project's folder first
# on the import path. Take it off before anything else is imported (see launcher.SAFE_PATH).
if not sys.flags.safe_path:
    del sys.path[0]

from .launcher import main  # noqa: E402

raise SystemExit(main())
