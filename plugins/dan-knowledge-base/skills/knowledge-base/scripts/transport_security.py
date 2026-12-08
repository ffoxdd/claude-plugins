"""Whether this interpreter can reach an API over TLS 1.3, checked before the
first request rather than discovered as a failure of it.

A host may refuse the handshake of an interpreter whose `ssl` cannot negotiate
TLS 1.3, as Fathom's does, and an adapter reduces every network failure to an
exception type and retries it, so such an interpreter looks like a flaky
network: a run of retries ending in a gap, every time. macOS's own
`/usr/bin/python3` is that interpreter (Python 3.9, LibreSSL 2.8.3), and it is
what a bare `python3` resolves to in a plain macOS shell.

**The adapters run under `uv`, and that is what normally keeps this away.** Each
one declares `requires-python = ">=3.10"` in its inline script metadata, and
3.10 is the first Python to require OpenSSL 1.1.1 or newer (PEP 644), the first
OpenSSL with TLS 1.3, and to drop LibreSSL. `uv run` picks an interpreter that
satisfies the floor: a managed one first, then one on the system, downloading a
managed one only when neither exists, and failing rather than falling back below
the floor when it cannot. What the floor does not guarantee:

  * An interpreter named explicitly, by `uv run --python` or `UV_PYTHON`, wins
    over the script's floor with a warning, so a 3.9 can still be chosen.
  * A Python of 3.10 or later built against an OpenSSL compiled without TLS 1.3
    satisfies the floor and still cannot speak it.
  * Running a script with a bare `python3` consults no metadata at all.

So the clients refuse such an interpreter by name, here, before any request, and
the refusal is final: retrying cannot change the interpreter.

An `http://` API base needs no TLS and is not checked. That is what lets the
test suite drive the adapters against stub servers under whatever Python it
runs on, macOS's 3.9 included.
"""

import sys
import urllib.parse

try:
    import ssl

except ImportError:  # a Python built without ssl speaks no TLS at all
    ssl = None


class InterpreterRefused(Exception):
    """This interpreter cannot speak TLS 1.3. The message names the interpreter,
    its TLS library and the fix; it carries nothing a request returned."""


def require_tls_1_3(api_base):
    """Raises InterpreterRefused when `api_base` is an https URL and this
    interpreter's `ssl` cannot negotiate TLS 1.3."""
    if urllib.parse.urlsplit(api_base).scheme != "https" or supports_tls_1_3():
        return

    raise InterpreterRefused(refusal(urllib.parse.urlsplit(api_base).hostname))


def supports_tls_1_3():
    """Read when asked, not at import, so a test can stand a capability in."""
    return ssl is not None and bool(getattr(ssl, "HAS_TLSv1_3", False))


def refusal(host):
    library = ssl.OPENSSL_VERSION if ssl is not None else "no ssl module"
    version = ".".join(str(part) for part in sys.version_info[:3])

    return (f"{sys.executable} (Python {version}, {library}) cannot negotiate TLS 1.3, "
            f"which the adapters require of a connection to {host}; nothing was requested. "
            "Run the adapter as `uv run <SKILL_DIR>/scripts/<adapter>.py ...`, which chooses a "
            "Python with a TLS 1.3 library from the script's own metadata, and without "
            "`--python` or `UV_PYTHON` naming another.")
