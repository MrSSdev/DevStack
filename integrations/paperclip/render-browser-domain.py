#!/usr/bin/env python3
"""Render the existing nginx browser vhost; never inspect/install a backend."""

import argparse
from pathlib import Path
import re


TEMPLATE = Path(__file__).with_name("browser-domain.nginx.in")


def path_token(path):
    if (re.fullmatch(r"/[A-Za-z0-9._/-]+", path) is None
            or any(part in {"", ".", ".."} for part in path.split("/")[1:])):
        raise ValueError("use a literal absolute certificate path without traversal or nginx directives")
    return path


def render(backend_port, certificate, certificate_key, *, tls_port=443):
    if type(backend_port) is not int or not 1024 <= backend_port <= 65535:
        raise ValueError("specify the proven existing HTTP loopback backend port")
    if type(tls_port) is not int or not (tls_port == 443 or 1024 <= tls_port <= 65535):
        raise ValueError("TLS must use 443; a high port is allowed only for a disposable fixture")
    if backend_port == tls_port:
        raise ValueError("the TLS frontend and the HTTP backend must be distinct")
    certificate, certificate_key = path_token(certificate), path_token(certificate_key)
    if certificate == certificate_key:
        raise ValueError("the leaf certificate and key must be separate files")
    authority = "paperclip.local" if tls_port == 443 else f"paperclip.local:{tls_port}"
    values = {
        "BROWSER_AUTHORITY": authority,
        "TLS_PORT": str(tls_port),
        "BACKEND_PORT": str(backend_port),
        "CERTIFICATE": certificate,
        "CERTIFICATE_KEY": certificate_key,
    }
    text = TEMPLATE.read_text(encoding="utf-8")
    keys = set(re.findall(r"@([A-Z_]+)@", text))
    if keys != values.keys():
        raise ValueError("the versioned browser vhost template is incomplete")
    return re.sub(r"@([A-Z_]+)@", lambda match: values[match.group(1)], text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-port", type=int, required=True)
    parser.add_argument("--certificate", required=True)
    parser.add_argument("--certificate-key", required=True)
    parser.add_argument("--fixture-tls-port", type=int, default=443,
                        help="disposable fixture only; omit for the canonical HTTPS panel")
    args = parser.parse_args()
    try:
        config = render(args.backend_port, args.certificate, args.certificate_key, tls_port=args.fixture_tls_port)
    except ValueError as error:
        parser.error(str(error))
    print(config, end="")


if __name__ == "__main__":
    main()
