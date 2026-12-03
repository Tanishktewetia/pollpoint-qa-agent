"""Local practice panel, not a production assignment service."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if __name__ == "__main__":
    handler = partial(SimpleHTTPRequestHandler, directory=str(Path(__file__).parent))
    ThreadingHTTPServer(("0.0.0.0", 8080), handler).serve_forever()
