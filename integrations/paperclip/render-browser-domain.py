#!/usr/bin/env python3
"""Render the existing nginx browser vhost; never inspect/install a backend."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "daemon"))
from panel_domains import is_digest, route_witness


TEMPLATE = Path(__file__).with_name("browser-domain.nginx.in")


def path_token(path):
    if (re.fullmatch(r"/[A-Za-z0-9._/-]+", path) is None
            or any(part in {"", ".", ".."} for part in path.split("/")[1:])):
        raise ValueError("use a literal absolute certificate path without traversal or nginx directives")
    return path


def render(backend_port, certificate, certificate_key, *, paperclip_commit, server_bundle, tls_port=443):
    if not is_digest(paperclip_commit, 40) or not is_digest(server_bundle, 64):
        raise ValueError("specify the exact verified Paperclip commit and server bundle digest")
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
        "ROUTE_WITNESS": route_witness(paperclip_commit, server_bundle, backend_port),
    }
    text = TEMPLATE.read_text(encoding="utf-8")
    keys = set(re.findall(r"@([A-Z_]+)@", text))
    if keys != values.keys():
        raise ValueError("the versioned browser vhost template is incomplete")
    return re.sub(r"@([A-Z_]+)@", lambda match: values[match.group(1)], text)


def registration(backend_port, certificate, certificate_key, *, paperclip_commit, server_bundle):
    config = render(backend_port, certificate, certificate_key, paperclip_commit=paperclip_commit,
                    server_bundle=server_bundle)
    return {
        "version": 2, "paperclipCommit": paperclip_commit, "serverBundleSha256": server_bundle,
        "backendPort": backend_port, "vhostSha256": hashlib.sha256(config.encode("utf-8")).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-port", type=int, required=True)
    parser.add_argument("--certificate", required=True)
    parser.add_argument("--certificate-key", required=True)
    parser.add_argument("--paperclip-commit", required=True)
    parser.add_argument("--server-bundle-digest", required=True)
    parser.add_argument("--registration", action="store_true",
                        help="emit the fixed root-managed handoff instead of nginx text")
    parser.add_argument("--fixture-tls-port", type=int, default=443,
                        help="disposable fixture only; omit for the canonical HTTPS panel")
    args = parser.parse_args()
    try:
        inputs = (args.backend_port, args.certificate, args.certificate_key)
        provenance = {"paperclip_commit": args.paperclip_commit, "server_bundle": args.server_bundle_digest}
        if args.registration:
            if args.fixture_tls_port != 443:
                raise ValueError("a disposable high-port route cannot be enrolled for publication")
            config = json.dumps(registration(*inputs, **provenance), sort_keys=True) + "\n"
        else:
            config = render(*inputs, **provenance, tls_port=args.fixture_tls_port)
    except ValueError as error:
        parser.error(str(error))
    print(config, end="")


if __name__ == "__main__":
    main()
