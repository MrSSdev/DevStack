#!/usr/bin/env python3
"""Check a disposable pinned Paperclip instance through two real local TLS hosts."""

import argparse
from base64 import b64encode
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import re
from secrets import token_bytes
import socket
import ssl
import sys
import unittest
from urllib.parse import urlsplit
from uuid import UUID


BOARD_HOST = "paperclip.local"
API_HOST = "paperclip-machine.fixture.test"
LOGIN = "board-fixture@paperclip.invalid"
PIN = Path(__file__).resolve().parents[3] / "integrations/paperclip/native-readiness.pin"
AUTH_COMPANIES = "/api/companies"


class CheckFailure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailure(message)


def fixture_origin(raw, host):
    """Refuse the live defaults, credentials, and resolutions outside loopback."""
    try:
        split = urlsplit(raw)
        port = split.port
    except ValueError:
        raise CheckFailure("invalid disposable origin") from None
    require(
        port is not None and 1024 <= port <= 65535
        and raw == f"https://{host}:{port}", "use the exact fixture host and an unprivileged HTTPS port",
    )
    return raw, host, port


def fixture_company(raw):
    try:
        parsed = UUID(raw)
    except ValueError:
        raise CheckFailure("invalid synthetic company identifier") from None
    require(str(parsed) == raw, "expected the canonical synthetic company identifier")
    return str(parsed)


def upstream_pin(pin=PIN):
    matches = re.findall(r"^upstream ([0-9a-f]{40})$", pin.read_text(), re.MULTILINE)
    require(len(matches) == 1, "missing or ambiguous versioned Paperclip pin")
    return matches[0]


def check_health(body, commit):
    require(isinstance(body, dict), "Paperclip health response is not a JSON object")
    required = {
        "status": "ok",
        "deploymentMode": "authenticated",
        "deploymentExposure": "private",
        "bootstrapStatus": "ready",
        "bootstrapInviteActive": False,
        "commit": commit,
    }
    require(body.get("bootstrapInviteActive") is False
            and all(body.get(field) == expected for field, expected in required.items()),
            "unexpected pinned private Paperclip health, mode or provisioning status")


class LoopbackHttps(http.client.HTTPSConnection):
    """Observe TLS against the fixture address without changing system DNS."""

    def __init__(self, host, port, context):
        super().__init__(host, port, context=context, timeout=5)
        self.tls_context = context

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        try:
            self.sock = self.tls_context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def assert_https(origin, ca, commit, *, route_witness=None, canonical_ui=False):
    _, host, port = origin
    context = ssl.create_default_context(cafile=str(ca))
    with closing(LoopbackHttps(host, port, context)) as conn:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        require(response.status == 200, "Paperclip health HTTPS status is not 200")
        if route_witness is not None:
            require(response.headers.get_all("X-DevStack-Paperclip-Route") == [route_witness],
                    "HTTPS response did not come through the rendered browser route")
        ui_witness = response.headers.get_all("X-DevStack-Paperclip-Canonical-UI")
        require(ui_witness == (["enforced-v1"] if canonical_ui else None),
                "backend canonical UI attestation did not match the selected origin and mode")
        raw = response.read(65537)
        require(len(raw) <= 65536, "Paperclip health response exceeded the fixture read budget")
        try:
            health = json.loads(raw)
        except (ValueError, RecursionError):
            raise CheckFailure("invalid Paperclip health JSON") from None
        check_health(health, commit)
    with closing(LoopbackHttps(host, port, context)) as conn:
        conn.request("GET", AUTH_COMPANIES)
        require(conn.getresponse().status in {401, 403}, "anonymous private API access was not denied")


def assert_no_private_browser_panel(private_origin, ca):
    _, host, port = private_origin
    tls = ssl.create_default_context(cafile=str(ca))
    for path in ("/", "/index.html", "/dashboard", "/_plugins/fixture/ui/index.html"):
        with closing(LoopbackHttps(host, port, tls)) as conn:
            conn.request("GET", path, headers={"Accept": "text/html"})
            response = conn.getresponse()
            require(response.status == 404 and response.read(1) == b"",
                    "machine ingress still served a browser panel route")



def assert_event_upgrade_origins(browser, disallowed_origin, ca, path, cookies):
    origin, host, port = browser
    tls = ssl.create_default_context(cafile=str(ca))
    headers = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Cookie": "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies),
    }
    for request_origin, expected in ((origin, 101), (disallowed_origin, 403)):
        with closing(LoopbackHttps(host, port, tls)) as conn:
            conn.request("GET", path, headers={
                **headers,
                "Sec-WebSocket-Key": b64encode(token_bytes(16)).decode("ascii"),
                "Origin": request_origin,
            })
            response = conn.getresponse()
            require(response.status == expected,
                    f"live-events upgrade expected HTTP {expected}, received {response.status}")
            upgraded = response.headers.get("Upgrade", "").lower() == "websocket"
            require(upgraded == (expected == 101), "unexpected live-events Upgrade response header")


def assert_board(browser_endpoint, company_id, password, chromium=None, *, ca, disallowed_origin=None):
    browser_origin = browser_endpoint[0]
    from playwright.sync_api import sync_playwright  # stdlib checks need no Playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            chromium_sandbox=True,
            executable_path=chromium,
            args=[
                "--no-proxy-server",
                f"--host-resolver-rules=MAP {BOARD_HOST} 127.0.0.1, "
                f"MAP {API_HOST} 127.0.0.1, MAP * ~NOTFOUND",
            ],
        )
        try:
            # No certificate bypass. The same disposable CA must be trusted by Chromium.
            context = browser.new_context()
            page = context.new_page()
            result = page.goto(browser_origin + "/", wait_until="domcontentloaded", timeout=15_000)
            require(result is not None and result.status == 200, "Paperclip board did not load")
            require(urlsplit(page.url).netloc == urlsplit(browser_origin).netloc
                    and urlsplit(page.url).scheme == "https",
                    "browser did not remain at the selected HTTPS origin")
            result = page.evaluate(
                """async ({email, password}) => {
                    const response = await fetch('/api/auth/sign-in/email', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({email, password}),
                        redirect: 'error',
                        signal: AbortSignal.timeout(8000),
                    });
                    return response.ok;
                }""", {"email": LOGIN, "password": password},
            )
            require(result, "synthetic browser login failed at the selected origin")
            cookies = context.cookies(browser_origin)
            require(
                any("session_token" in cookie["name"] and cookie["secure"] and cookie["httpOnly"]
                    and cookie["domain"] == urlsplit(browser_origin).hostname
                    for cookie in cookies),
                "canonical origin did not receive a host-scoped Secure HttpOnly session cookie",
            )
            observed = page.evaluate(
                """async (id) => {
                    const response = await fetch('/api/companies', {signal: AbortSignal.timeout(8000)});
                    if (!response.ok) return false;
                    const rows = await response.json();
                    return Array.isArray(rows) && rows.some(company => company.id === id);
                }""", company_id,
            )
            require(observed, "synthetic board could not read the seeded fixture company")
            opened = page.evaluate(
                """async (id) => new Promise(resolve => {
                    const url = new URL('/api/companies/' + id + '/events/ws', window.location.href);
                    url.protocol = 'wss:';
                    const connection = new WebSocket(url);
                    const timer = setTimeout(() => {
                        connection.close();
                        resolve(false);
                    }, 8000);
                    connection.onopen = () => {
                        clearTimeout(timer);
                        connection.close(1000);
                        resolve(true);
                    };
                    connection.onerror = () => {
                        clearTimeout(timer);
                        resolve(false);
                    };
                })""", company_id,
            )
            require(opened, "authenticated Paperclip live-events WebSocket did not open")
            if disallowed_origin is not None:
                path = f"/api/companies/{company_id}/events/ws"
                assert_event_upgrade_origins(
                    browser_endpoint, disallowed_origin, ca, path, context.cookies(browser_origin + path),
                )
                if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
                    assert_queue_release(page, browser_origin)
        finally:
            browser.close()


def assert_queue_release(page, browser_origin):
    # Only this disposable, migrated instance has a synthetic admin and an empty queue.
    manual = page.evaluate("""async () => {
        const path = '/api/instance/task-drain';
        const status = await fetch(path);
        if (!status.ok || (await status.json()).draining !== false) return false;
        const result = await fetch(path, { method: 'POST', headers: {'Content-Type': 'application/json'},
            body: '{}', redirect: 'error' });
        return result.ok;
    }""")
    require(manual, "could not hold the empty fixture queue")
    releases = []
    page.on("request", lambda req: releases.append(True) if req.method == "DELETE"
            and urlsplit(req.url).path == "/api/instance/task-drain" else None)
    page.goto(browser_origin + "/instance/task-queue", wait_until="domcontentloaded", timeout=15_000)
    confirm = page.get_by_role("button", name="Potwierdzam wznowienie kolejki", exact=True)
    confirm.wait_for(timeout=15_000)
    require(not releases, "opening the queue must not resume it")
    confirm.click()
    page.get_by_role("status").filter(has_text="Kolejka została wznowiona").wait_for(timeout=10_000)
    require(len(releases) == 1 and page.evaluate("""async () => {
        const result = await fetch('/api/instance/task-drain');
        return result.ok && (await result.json()).draining === false;
    }"""), "expected exactly one confirmed release of the synthetic queue")


class UnitTests(unittest.TestCase):
    def test_only_exact_disposable_origins(self):
        self.assertEqual(fixture_origin("https://paperclip.local:18443", BOARD_HOST)[1:], (BOARD_HOST, 18443))
        for target in (
            "https://paperclip.local", "https://paperclip.local:443", "https://devstack.test:17443",
            "https://paperclip.local:18443/health", "https://user@paperclip.local:18443",
            "https://paperclip.local:not-a-port", "http://paperclip.local:18443",
        ):
            with self.subTest(target=target), self.assertRaises(CheckFailure):
                fixture_origin(target, BOARD_HOST)

    def test_requires_exact_pinned_private_and_seeded_health(self):
        commit = upstream_pin()
        body = {"status": "ok", "deploymentMode": "authenticated", "deploymentExposure": "private",
                "bootstrapStatus": "ready", "bootstrapInviteActive": False, "commit": commit}
        check_health(body, commit)
        for key, value in {
            "status": "starting", "deploymentMode": "local_trusted", "deploymentExposure": "public",
            "bootstrapStatus": "bootstrap_pending", "bootstrapInviteActive": 0, "commit": "f" * 40,
        }.items():
            with self.subTest(key=key), self.assertRaises(CheckFailure):
                check_health({**body, key: value}, commit)

    def test_canonical_company_identifier(self):
        sample = "20000000-0000-4000-8000-000000000001"
        self.assertEqual(fixture_company(sample), sample)
        with self.assertRaises(CheckFailure):
            fixture_company(sample + "/not-a-company")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run pure fixture checks only")
    parser.add_argument("--phase", choices=("baseline", "migrated"), default="migrated")
    parser.add_argument("--browser-origin")
    parser.add_argument("--private-origin")
    parser.add_argument("--ca", type=Path)
    parser.add_argument("--company")
    parser.add_argument("--chromium", help="browser binary supplied by the disposable CI runner")
    parser.add_argument("--browser-route-witness")
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(UnitTests)).wasSuccessful() else 1

    try:
        require(args.private_origin and args.ca and args.company, "private origin, CA and synthetic company are required")
        company = fixture_company(args.company)
        private = fixture_origin(args.private_origin, API_HOST)
        require(args.phase == "baseline" or args.browser_origin, "migrated phase requires the new browser origin")
        browser = private if args.phase == "baseline" else fixture_origin(args.browser_origin, BOARD_HOST)
        require(browser == private or browser[2] != private[2], "expected separate disposable TLS listeners")
        password = os.environ.get("PAPERCLIP_BROWSER_FIXTURE_PASSWORD")
        require(password, "password for the synthetic board fixture was not configured")
        pin = upstream_pin()
        assert_https(private, args.ca, pin)
        if browser != private:
            if args.browser_route_witness is not None:
                require(re.fullmatch(r"[0-9a-f]{64}", args.browser_route_witness),
                        "invalid expected browser route witness")
            assert_https(browser, args.ca, pin, route_witness=args.browser_route_witness, canonical_ui=True)
            assert_no_private_browser_panel(private, args.ca)
        assert_board(browser, company, password, args.chromium, ca=args.ca,
                     disallowed_origin=private[0] if browser != private else None)
    except CheckFailure as error:
        print(f"Paperclip disposable browser-domain check failed: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # External exceptions may include headers, test data or local paths.
        print(f"Paperclip disposable browser-domain check failed: {type(error).__name__}", file=sys.stderr)
        return 1
    print(f"Paperclip {args.phase}: pinned private TLS, synthetic board login, company and live events PASS")
    if args.phase == "migrated":
        print("Paperclip private machine ingress no longer serves the panel HTML")
        print("Paperclip live-events upgrade: canonical Origin 101, machine Origin 403")
    return 0


if __name__ == "__main__":
    sys.exit(main())
