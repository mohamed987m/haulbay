"""Platform-specific (Windows): one small module per seam of
app/platform/, each with the same public names as its Linux neighbour. The
seams import these only on Windows; the tests import them on Linux with the
Win32 door (`winapi`) replaced by fakes."""
