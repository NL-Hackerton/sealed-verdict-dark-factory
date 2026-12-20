"""Check tools shared by the factory command-line wrappers in ``factory/bin``.

Each module exposes ``main(argv) -> int``. Exit code 3 is reserved across these tools for
usage and environment errors (bad arguments, docker or Playwright unavailable), so that it
never collides with a tool's documented result codes.
"""
