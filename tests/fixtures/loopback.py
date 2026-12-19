"""A test HTTP server on both loopback addresses.

The fixtures serve a second origin as http://localhost:<port>. Windows
resolves "localhost" to ::1 first and retries a refused connection for
about a second before it tries 127.0.0.1, so a server on 127.0.0.1 alone
made every localhost request about 1 s slower there (the size tests timed
out). This server also listens on ::1, same port: loopback only, never an
outside address.
"""

from __future__ import annotations

import errno
import http.server
import socket
import threading


class _V6Server(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


class Servers:
    """The 127.0.0.1 server (`main`, as before) and its ::1 twin, if any."""

    def __init__(self, handler, poll_interval: float = 0.5):
        for _attempt in range(5):
            self.main = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self.port = self.main.server_address[1]
            self.all = [self.main]
            try:
                self.all.append(_V6Server(("::1", self.port), handler))
                break
            except OSError as e:
                if e.errno != errno.EADDRINUSE or _attempt == 4:
                    break             # no IPv6 loopback: "localhost" is IPv4 only then
                self.main.server_close()     # ::1 has this port taken: a new pair
        for httpd in self.all:
            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": poll_interval},
                             daemon=True).start()

    def stop(self) -> None:
        for httpd in self.all:
            httpd.shutdown()
            httpd.server_close()


def serve(handler, poll_interval: float = 0.5) -> Servers:
    return Servers(handler, poll_interval)
