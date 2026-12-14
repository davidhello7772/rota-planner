"""Encrypted connections whose certificate is really checked.

One place for the mail server (``mail.py``), the WebDAV server
(``places.py``) and the coordinator's Google scripts (``appscript.py``). On a
Mac, the Python from python.org comes without a list of trusted authorities
(until its "Install Certificates" step is run, which needs pip); the list of
the system is then read with the Mac's own ``security`` tool. Nothing here ever turns checking off.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import subprocess
import sys
import threading
from typing import Any, Callable, Dict, Optional, Tuple

# Apple's own list of trusted authorities only: other keychains can hold certificates that are not trusted.
MAC_KEYCHAINS = ("/System/Library/Keychains/SystemRootCertificates.keychain",)
_mac_roots: Optional[str] = None
_lock = threading.Lock()


def _system_roots() -> str:
    """The Mac's trusted authorities, as PEM text (empty when they cannot be read)."""
    global _mac_roots
    with _lock:
        if _mac_roots is None:
            found = []
            for keychain in MAC_KEYCHAINS:
                try:
                    answer = subprocess.run(["/usr/bin/security", "find-certificate", "-a", "-p", keychain],
                                            capture_output=True, text=True, timeout=10)
                    found.append(answer.stdout)
                except (OSError, subprocess.SubprocessError):
                    pass
            _mac_roots = "\n".join(found)
        return _mac_roots


def context() -> ssl.SSLContext:
    """A context that checks the server's certificate and name."""
    made = ssl.create_default_context()
    if sys.platform == "darwin" and not made.cert_store_stats().get("x509_ca"):
        roots = _system_roots()
        if "BEGIN CERTIFICATE" in roots:
            try:
                made.load_verify_locations(cadata=roots)
            except ssl.SSLError:
                pass  # checking stays on: the connection will be refused, and said so
    return made


class TooSlow(Exception):
    """The whole exchange went past its time limit."""


class TooBig(Exception):
    """The answer went past its size limit."""


def fetch(open_connection: Callable[[], Any], method: str, target: str, body: Optional[bytes],
          headers: Dict[str, str], limit: int, timeout: float) -> Tuple[int, Any, bytes]:
    """One request, as (status, headers, body). The whole exchange has a time limit,
    however slowly the server feeds it (``TooSlow``), and the answer a size limit
    (``TooBig``). Any other trouble (``OSError``, ``ssl.SSLError``,
    ``http.client.HTTPException``…) is left to the caller to put in words."""
    connection = None
    late = threading.Event()

    def cut() -> None:
        late.set()
        try:
            if connection is not None and connection.sock is not None:
                connection.sock.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting
                connection.sock.close()
        except OSError:
            pass

    watchdog = threading.Timer(timeout * 3 + len(body or b"") / 20_000, cut)
    watchdog.daemon = True
    try:
        connection = open_connection()
        watchdog.start()
        connection.request(method, target, body=body, headers=headers)
        response = connection.getresponse()
        chunks, size = [], 0
        while True:
            chunk = response.read1(65536)
            if late.is_set():
                raise TooSlow()
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise TooBig()
            chunks.append(chunk)
        if late.is_set():
            raise TooSlow()
        return response.status, response.headers, b"".join(chunks)
    except (OSError, http.client.HTTPException, ValueError):
        if late.is_set():
            raise TooSlow() from None
        raise
    finally:
        watchdog.cancel()
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
