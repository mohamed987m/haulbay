"""PyInstaller entry of the app program `haulbay`."""
import sys

if sys.argv[1:2] == ["--yt-dlp"]:
    # app/hls/page_reader.py runs yt-dlp as this program
    import os

    import yt_dlp

    # a windowed program (Windows) may start with no sys.stdout although the
    # reader gave it pipes: the -J answer must still reach them
    if sys.stdout is None:
        sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace")

    sys.exit(yt_dlp.main(sys.argv[2:]))

from app.main import main

sys.exit(main())
