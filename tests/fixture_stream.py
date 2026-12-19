"""Shared HLS fixture builder for the tests (ffmpeg-only, localhost only).

Builds a fMP4 stream with 5-second segments: a video track, a separate audio
track, and one media playlist per "variant" so tests can point a master at
several variants that all resolve to real, playable content.
"""

from __future__ import annotations

import os
import shutil


def _run(cmd, cwd):
    import subprocess

    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{r.stderr[-2000:]}")


def build_hls_tracks(work: str, seconds: int = 30, seg: int = 5,
                     variants: int = 1) -> str:
    """Create <work>/site with the built stream; return the site directory."""
    from app.media import tools

    ffmpeg = tools.find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found")
    site = os.path.join(work, "site")
    if os.path.isdir(site):
        shutil.rmtree(site)
    os.makedirs(site)

    common = ["-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
              "-hls_time", str(seg), "-hls_list_size", "0",
              "-hls_segment_type", "fmp4"]
    _run([ffmpeg, "-y", "-f", "lavfi", "-i",
          f"testsrc2=size=640x480:rate=15:duration={seconds}",
          "-c:v", "libx264", "-preset", "ultrafast", *common,
          "-hls_fmp4_init_filename", "init-v.mp4",
          "-hls_segment_filename", "v-%d.m4s", "v.m3u8"],
         cwd=site)
    _run([ffmpeg, "-y", "-f", "lavfi", "-i",
          f"sine=frequency=440:sample_rate=44100:duration={seconds}",
          "-c:a", "aac", *common,
          "-hls_fmp4_init_filename", "init-a.mp4",
          "-hls_segment_filename", "a-%d.m4s", "a.m3u8"],
         cwd=site)
    return site
