"""Tests that make REAL Windows calls. Run only by
tools/verify_windows.py on Windows (the Linux gate never collects them).
Account-touching tests use `haulbay-test-<random>` names and remove them;
they run on CI and on a real Windows machine."""
