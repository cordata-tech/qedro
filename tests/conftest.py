"""Fixtures shared across the test modules."""

import threading
from http.server import ThreadingHTTPServer

import pytest
from hypothesis import settings

# Loaded for Hypothesis, which also draws values from the constants of the project's
# modules loaded at that moment. qedro loads this module only when it writes a PDF, so
# without this line the examples depend on which tests ran before in the same process,
# and with `-n` that changes from run to run.
import qedro.pdf  # noqa: F401

from .lineage_api import handler

# Hypothesis's own profile for CI, on every machine: `python -m pytest` gives the same
# examples in every run of the whole suite, with and without `-n`, and neither the
# deadline nor the check for slow generation can fail a slow runner. To search with new
# random examples, run pytest with `--hypothesis-profile=default`.
#
# To repeat a failure from CI with the same examples, use CI's Python version and run
#
#     python -m pytest -k <test name>
#
# without a file path, because some test files load modules from `tools/`, whose constants
# count too. `pytest` in place of `python -m pytest` can change a few examples: without
# `-n`, its launcher script counts as one more module. Between Linux and macOS, the last
# digits of a very large integer can still differ.
settings.load_profile("ci")


@pytest.fixture
def serve():
    running = []

    def _serve(backend):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler(backend))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        running.append((httpd, thread))
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    yield _serve

    for httpd, thread in running:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
