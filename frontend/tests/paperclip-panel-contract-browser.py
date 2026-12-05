"""Acceptance for the future Paperclip panel. Run against the implemented DevStack UI.

The responses below are intercepted only in the test browser. The current
#103 panel is expected to fail because it does not consume this contract.
"""

import argparse
import re
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


STATE = "/api/paperclip/admin/state"
STOP = "/api/paperclip/admin/stop"
PROJECT = "a" * 32
SESSION = "b" * 32
RUNS = [f"40000000-0000-4000-8000-{i:012d}" for i in range(1, 4)]


def active_run(run_id, *, can_stop):
    return {"project_id": PROJECT, "session_id": SESSION, "run_id": run_id,
            "state": "running", "can_stop": can_stop}


def check_panel(browser, origin):
    with browser.new_context(viewport={"width": 320, "height": 640}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(8000)
        project = {"project_id": PROJECT, "name": "Projekt " + "długanazwafikstury" * 8,
                   "cap": {"profile": "none", "revision": "initial"},
                   "access": {"state": "confirmed", "profile": "none"}, "set_cap_profiles": []}
        snapshot = {"integration": {"state": "blocked"}, "projects": [project],
                    "active": {"state": "confirmed", "runs": []}}
        shell = {
            "/api/session": {"authenticated": True, "csrf": "panel-fixture", "password_required": True},
            "/api/state": {"services": {}, "projects": [], "preferences": {"theme": "light"}},
            "/api/extensions": [{"id": "local-ai", "menu": {"label": "AI", "icon": "package", "order": 90}}],
            "/api/notifications/poll": {"items": [], "unread": 0, "categories": []},
        }
        stops, unexpected, errors = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            request = route.request
            path = urlparse(request.url).path
            if (request.method, path) == ("GET", STATE):
                result = snapshot
            elif (request.method, path) == ("POST", STOP):
                stops.append((request.post_data_json, request.header_value("x-csrf-token")))
                result = {"settlement": "confirmed", "project_id": PROJECT, "session_id": SESSION,
                          "run_id": RUNS[1], "outcome": "stopped"}
                # The controller has already admitted a successor by the next read.
                snapshot["active"]["runs"] = [active_run(RUNS[2], can_stop=True)]
            elif path.startswith(("/api/ai/", "/api/paperclip/")):
                unexpected.append((request.method, path))
                route.fulfill(status=404, json={"ok": False})
                return
            else:
                result = shell.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        integration = page.get_by_role("region", name="Integracja Paperclip", exact=True)
        access = page.get_by_role("region", name="Dostęp do projektu", exact=True)
        sessions = page.get_by_role("region", name="Sesje agentów", exact=True)
        dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?", exact=True)
        apply = access.get_by_role("button", name="Zleć zmianę profilu", exact=True)
        rw = access.get_by_role("radio", name="Odczyt i zapis", exact=True)
        confirmed = access.get_by_role("status").filter(has_text="Potwierdzony profil")
        stop = sessions.get_by_role("button", name="Zatrzymaj sesję", exact=True)
        expect(integration.get_by_text("Zablokowana", exact=True)).to_be_visible()
        access.get_by_label("Projekt", exact=True).select_option(PROJECT)
        expect(confirmed).to_contain_text("Brak dostępu")
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)
        expect(stop).to_have_count(0)

        snapshot["integration"]["state"] = "unknown"
        snapshot["active"] = {"state": "unknown"}
        project["cap"] = {"profile": "developer", "revision": "stored-rw"}
        project["access"] = {"state": "unknown"}
        expect(integration.get_by_text("Stan nieznany", exact=True)).to_be_visible()
        expect(access.get_by_role("status").filter(has_text="Zapisany limit")).to_contain_text("Odczyt i zapis")
        expect(confirmed).to_have_count(0)
        expect(sessions.get_by_text("Stan nieznany", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Brak sesji agentów.", exact=True)).to_have_count(0)
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)
        expect(stop).to_have_count(0)

        snapshot["integration"]["state"] = "verified"
        snapshot["active"] = {"state": "confirmed", "runs": [active_run(RUNS[0], can_stop=False)]}
        project["cap"] = {"profile": "read-only", "revision": "confirmed-ro"}
        project["access"] = {"state": "confirmed", "profile": "read-only"}
        project["set_cap_profiles"] = ["none", "read-only"]
        expect(integration.get_by_text("Zweryfikowana", exact=True)).to_be_visible()
        expect(confirmed).to_contain_text("Tylko odczyt")
        expect(rw.and_(page.locator(":enabled"))).to_have_count(0)
        access.get_by_role("radio", name="Brak dostępu", exact=True).check()
        expect(apply).to_be_enabled()
        expect(confirmed).to_contain_text("Tylko odczyt")
        expect(sessions.get_by_text(RUNS[0], exact=True)).to_be_visible()
        expect(stop).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        snapshot["active"]["runs"][0]["can_stop"] = True
        expect(stop).to_be_visible()
        stop.focus()
        page.keyboard.press("Enter")
        expect(dialog.get_by_text(SESSION, exact=True)).to_be_visible()
        expect(dialog.get_by_text(RUNS[0], exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="Anuluj", exact=True)).to_be_focused()
        assert dialog.evaluate("dialog => dialog.scrollWidth <= dialog.clientWidth")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(stop).to_be_focused()

        stop.click()
        expect(dialog.get_by_text(RUNS[0], exact=True)).to_be_visible()
        snapshot["active"]["runs"] = [active_run(RUNS[1], can_stop=True)]
        expect(dialog).to_have_count(0)
        expect(sessions.get_by_text(RUNS[1], exact=True)).to_be_visible()
        assert not stops
        stop.click()
        expect(dialog.get_by_text(SESSION, exact=True)).to_be_visible()
        expect(dialog.get_by_text(RUNS[1], exact=True)).to_be_visible()
        dialog.get_by_role("button", name="Potwierdź zatrzymanie", exact=True).click()
        expect(sessions.get_by_text(RUNS[2], exact=True)).to_be_visible()
        expect(sessions.get_by_text(RUNS[1], exact=True)).to_have_count(0)
        expect(confirmed).to_contain_text("Tylko odczyt")
        assert stops == [({"project_id": PROJECT, "session_id": SESSION, "run_id": RUNS[1]}, "panel-fixture")]
        expect(access.get_by_role("checkbox")).to_have_count(0)
        expect(page.get_by_role("button", name=re.compile("awaryjn|wyślij do modelu", re.I))).to_have_count(0)
        expect(page.get_by_label("Model", exact=True)).to_have_count(0)
        expect(page.get_by_role("textbox", name="Polecenie")).to_have_count(0)
        assert not unexpected, unexpected
        assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Origin serving the implemented Paperclip panel")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        check_panel(browser, args.origin)
    print("PASS Paperclip panel contract at 320px, including replacement and exact Stop")


if __name__ == "__main__":
    main()
