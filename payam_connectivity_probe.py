"""Read-only reachability probe for the Payam ingestion endpoint.

This performs DNS resolution, TLS negotiation, and an unauthenticated GET.
It never sends article data, credentials, or a POST request.
"""
import http.client
import os
import socket
import ssl
import sys
from urllib.parse import urlparse


def main():
    raw = os.getenv("PAYAM_AGGREGATOR_INGEST_URL", "").strip()
    if not raw:
        raise SystemExit("PAYAM_AGGREGATOR_INGEST_URL is missing")

    parsed = urlparse(raw)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
            parsed.password or parsed.fragment or parsed.port not in (None, 443)):
        raise SystemExit("Endpoint URL is invalid: HTTPS on port 443 is required")

    try:
        socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
        print("DNS: OK")
    except socket.gaierror as exc:
        print("DNS: FAILED (" + type(exc).__name__ + ")")
        raise SystemExit(1)

    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query

    connection = http.client.HTTPSConnection(
        parsed.hostname, 443, timeout=10, context=ssl.create_default_context()
    )
    try:
        connection.request("GET", path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        status = response.status
        response.read(2048)
        print("TLS: OK")
        print("HTTP status: " + str(status))

        if status == 405:
            print("RESULT: REACHABLE; endpoint correctly rejects GET (POST-only route).")
        elif status == 404:
            print("RESULT: HOST REACHABLE; endpoint path not found (check URL path).")
            raise SystemExit(2)
        elif 300 <= status < 400:
            print("RESULT: HOST REACHABLE; redirect detected (delivery transport does not follow redirects).")
            raise SystemExit(2)
        elif status >= 500:
            print("RESULT: HOST REACHABLE; server returned an application/server error.")
            raise SystemExit(2)
        else:
            print("RESULT: HOST REACHABLE; inspect HTTP status against the expected POST-only route.")
            if status >= 400:
                raise SystemExit(2)
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        print("HTTPS: FAILED (" + type(exc).__name__ + ")")
        raise SystemExit(1)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
