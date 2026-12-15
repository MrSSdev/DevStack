"""Exercise the real Paperclip panel with backend replies intercepted in the test browser."""

import argparse
import re
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


STATE = "/api/paperclip/admin/state"
ACCESS = "/api/paperclip/admin/access"
STOP = "/api/paperclip/admin/stop"
RECOVER_OWNER = "/api/paperclip/admin/recover-owner"
PROJECT = "a" * 32
SESSION = "b" * 32
RUNS = [f"40000000-0000-4000-8000-{i:012d}" for i in range(1, 4)]


def active_run(run_id, *, can_stop):
    return {"project_id": PROJECT, "session_id": SESSION, "run_id": run_id,
            "state": "running", "can_stop": can_stop}


def app_responses():
    return {
        "/api/session": {"authenticated": True, "csrf": "panel-fixture", "password_required": True},
        "/api/state": {"services": {}, "projects": [], "preferences": {"theme": "light"}},
        "/api/extensions": [{"id": "local-ai", "menu": {"label": "AI", "icon": "package", "order": 90}}],
        "/api/notifications/poll": {"items": [], "unread": 0, "categories": [], "push_categories": []},
    }


def check_panel(browser, origin, width):
    with browser.new_context(viewport={"width": width, "height": 640}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(8000)
        project = {"project_id": PROJECT, "name": "Projekt " + "długanazwafikstury" * 8,
                   "cap": None, "access": {"state": "unknown"}, "set_cap_profiles": []}
        snapshot = {"integration": {"state": "blocked", "reason": "disabled"}, "projects": [project],
                    "admission": {"mode": "off", "revision": "c" * 32, "action": None},
                    "active": {"state": "confirmed", "runs": []}, "default_project_access": "none",
                    "executors": {"model_free": "unknown", "qwen": "unknown", "codex": "unknown"}}
        shell = app_responses()
        stops, grant_changes, unexpected, errors = [], [], [], []
        read_mode = "missing"
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            request = route.request
            path = urlparse(request.url).path
            if (request.method, path) == ("GET", STATE):
                if read_mode == "missing":
                    route.fulfill(status=404, json={"ok": False})
                    return
                if read_mode == "fake_envelope":
                    route.fulfill(json={**snapshot, "ok": True, "integration": {"state": "verified"},
                                        "active": {"state": "confirmed", "runs": [active_run(RUNS[0], can_stop=True)]}})
                    return
                result = {"integration": {"state": "verified"}, "projects": []} if read_mode == "invalid" else snapshot
            elif (request.method, path) == ("POST", STOP):
                stops.append((request.post_data_json, request.header_value("x-csrf-token")))
                result = {"settlement": "confirmed", "project_id": PROJECT, "session_id": SESSION,
                          "run_id": RUNS[1], "outcome": "stopped"}
                if len(stops) == 1:
                    # The controller has already admitted a successor by the next read.
                    snapshot["active"]["runs"] = [active_run(RUNS[2], can_stop=True)]
                elif len(stops) == 3:
                    # The exact current receipt is invalid without an object result in the envelope.
                    route.fulfill(json={**result, "run_id": RUNS[2], "ok": True})
                    return
            elif (request.method, path) == ("POST", ACCESS):
                grant_changes.append((request.post_data_json, request.header_value("x-csrf-token")))
                if len(grant_changes) == 1:
                    project["access"] = {"state": "recovery_required"}
                    route.fulfill(status=503, json={"ok": False, "error": "Cleanup unconfirmed"})
                    return
                project["cap"] = {"profile": "none", "revision": "revoked"}
                project["access"] = {"state": "confirmed", "profile": "none"}
                snapshot["active"]["runs"] = []
                result = {"state": "confirmed", "project_id": PROJECT, "cap": project["cap"], "drain": "confirmed"}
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
        confirm_stop = dialog.get_by_role("button", name="Potwierdź zatrzymanie", exact=True)
        expect(integration.get_by_text("Stan połączenia i blokady niedostępny.", exact=True)).to_be_visible()
        expect(confirmed).to_have_count(0)
        expect(stop).to_have_count(0)
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.status == 200):
            read_mode = "invalid"
        expect(integration.get_by_text("Stan połączenia i blokady niedostępny.", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_have_count(0)
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.status == 200):
            read_mode = "fake_envelope"
        # This poll is scheduled only after the prior response has been parsed.
        with page.expect_request(lambda request: urlparse(request.url).path == STATE):
            pass
        expect(integration.get_by_text("Stan połączenia i blokady niedostępny.", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_have_count(0)
        expect(stop).to_have_count(0)
        read_mode = "snapshot"
        expect(integration.get_by_text("Brak aktywnych sesji", exact=True)).to_be_visible()
        expect(integration.get_by_text("Brak potwierdzenia połączenia", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wstrzymane, zatrzymanie potwierdzone", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Brak sesji agentów.", exact=True)).to_be_visible()
        access.get_by_label("Projekt", exact=True).select_option(PROJECT)
        expect(access.get_by_role("status").filter(has_text="Zapisany limit")).to_contain_text("Stan nieznany")
        expect(confirmed).to_have_count(0)
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)
        expect(stop).to_have_count(0)

        # A fresh install has an open local gate but no enrolled integration.
        snapshot["admission"]["mode"] = "open"
        expect(integration.get_by_text("Brak lokalnej blokady", exact=True)).to_be_visible()
        expect(integration.get_by_text("Brak potwierdzenia połączenia", exact=True)).to_be_visible()
        snapshot["integration"] = {"state": "unknown"}
        snapshot["active"] = {"state": "unknown"}
        project["cap"] = {"profile": "developer", "revision": "stored-rw"}
        project["access"] = {"state": "unknown"}
        expect(integration.get_by_text("Brak lokalnej blokady", exact=True)).to_be_visible()
        expect(integration.get_by_text("Niepotwierdzone", exact=True)).to_be_visible()
        expect(access.get_by_role("status").filter(has_text="Zapisany limit")).to_contain_text("Odczyt i zapis")
        expect(confirmed).to_have_count(0)
        expect(sessions.get_by_text("Stan nieznany", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Brak sesji agentów.", exact=True)).to_have_count(0)
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)
        expect(stop).to_have_count(0)

        connection = integration.get_by_role("status", name="Połączenie wykonawcze Paperclip")
        snapshot["active"] = {"state": "confirmed", "runs": []}
        expect(connection).to_contain_text("Brak świeżego sygnału podczas bezczynności")
        snapshot["integration"]["channel"] = "recent"
        expect(connection).to_contain_text("Kanał ostatnio potwierdzony")
        expect(integration.get_by_role("status", name="Gotowość modeli")).to_contain_text("Stan nieznany")
        expect(integration.get_by_text("Brak aktywnych sesji", exact=True)).to_be_visible()
        expect(integration.get_by_text("Environments → Test provider", exact=False)).to_be_visible()
        expect(stop).to_have_count(0)
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        snapshot["integration"]["channel"] = True
        expect(connection).to_contain_text("Brak świeżego sygnału podczas bezczynności")
        snapshot["integration"] = {"state": "verified"}
        expect(sessions.get_by_text("Brak sesji agentów.", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_have_count(0)

        snapshot["admission"]["mode"] = "draining"
        snapshot["active"]["runs"] = [{**active_run(RUNS[0], can_stop=False), "profile": "read-only",
                                       "executor": "native_runner"}]
        project["cap"] = None
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_be_visible()
        expect(connection).to_contain_text("Potwierdzone dla aktywnej sesji")
        expect(integration.get_by_text("Wstrzymane, zatrzymanie niepotwierdzone", exact=True)).to_be_visible()
        expect(access.get_by_role("status").filter(has_text="Zapisany limit")).to_contain_text("Stan nieznany")
        expect(confirmed).to_have_count(0)
        expect(apply.and_(page.locator(":enabled"))).to_have_count(0)

        # Cap writes are exercised only after a future backend advertises a known revision and allowed profiles.
        project["cap"] = {"profile": "read-only", "revision": "confirmed-ro"}
        project["access"] = {"state": "confirmed", "profile": "read-only"}
        project["set_cap_profiles"] = ["none", "read-only"]
        expect(confirmed).to_contain_text("Tylko odczyt")
        expect(rw.and_(page.locator(":enabled"))).to_have_count(0)
        access.get_by_role("radio", name="Brak dostępu", exact=True).check()
        expect(apply).to_be_enabled()
        expect(confirmed).to_contain_text("Tylko odczyt")
        expect(sessions.get_by_text(RUNS[0], exact=True)).to_be_visible()
        expect(sessions.get_by_text("Profil sesji: Tylko odczyt", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Wykonawca: Paperclip Runner", exact=True)).to_be_visible()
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

        stop.press("Enter")
        expect(dialog.get_by_text(RUNS[0], exact=True)).to_be_visible()
        snapshot["active"]["runs"] = [active_run(RUNS[1], can_stop=True)]
        expect(dialog).to_have_count(0)
        expect(sessions.get_by_text(RUNS[1], exact=True)).to_be_visible()
        expect(sessions.get_by_text("Profil sesji: Nieznany", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Wykonawca: Niepotwierdzony", exact=True)).to_be_visible()
        assert not stops
        stop.press("Enter")
        expect(dialog.get_by_text(SESSION, exact=True)).to_be_visible()
        expect(dialog.get_by_text(RUNS[1], exact=True)).to_be_visible()
        confirm_stop.press("Enter")
        expect(sessions.get_by_text(RUNS[2], exact=True)).to_be_visible()
        expect(sessions.get_by_text(RUNS[1], exact=True)).to_have_count(0)
        expect(sessions.get_by_role("heading", name="Sesje agentów", exact=True)).to_be_focused()
        expect(confirmed).to_contain_text("Tylko odczyt")
        assert stops == [({"project_id": PROJECT, "session_id": SESSION, "run_id": RUNS[1]}, "panel-fixture")]

        stop.press("Enter")
        expect(dialog.get_by_text(RUNS[2], exact=True)).to_be_visible()
        confirm_stop.press("Enter")
        expect(integration.get_by_role("alert")).to_contain_text(f"Nie potwierdzono zatrzymania uruchomienia {RUNS[2]}")
        expect(sessions.get_by_text(RUNS[2], exact=True)).to_be_visible()
        assert stops[-1] == ({"project_id": PROJECT, "session_id": SESSION, "run_id": RUNS[2]}, "panel-fixture")

        stop.press("Enter")
        confirm_stop.press("Enter")
        expect(integration.get_by_role("alert")).to_contain_text(f"Nie potwierdzono zatrzymania uruchomienia {RUNS[2]}")
        expect(sessions.get_by_text(RUNS[2], exact=True)).to_be_visible()
        assert len(stops) == 3 and stops[2] == stops[1]

        no_access = access.get_by_role("radio", name="Brak dostępu", exact=True)
        no_access.press("Space")
        expect(no_access).to_be_checked()
        apply.press("Enter")
        expect(integration.get_by_role("alert")).to_contain_text("Nie potwierdzono cofnięcia dostępu")
        expect(access.get_by_role("alert")).to_contain_text("Wymagane odzyskanie")
        expect(access.get_by_role("status").filter(has_text="Zapisany limit")).to_contain_text("Tylko odczyt")
        expect(confirmed).to_have_count(0)
        expect(sessions.get_by_text(RUNS[2], exact=True)).to_be_visible()
        no_access.press("Space")
        expect(no_access).to_be_checked()
        apply.press("Enter")
        expect(confirmed).to_contain_text("Brak dostępu")
        expect(sessions.get_by_text("Brak sesji agentów.", exact=True)).to_be_visible()
        assert grant_changes == [({"project_id": PROJECT, "profile": "none", "previous_revision": "confirmed-ro"},
                                  "panel-fixture")] * 2
        expect(access.get_by_role("checkbox")).to_have_count(0)
        expect(page.get_by_role("button", name=re.compile("awaryjn|wyślij do modelu", re.I))).to_have_count(0)
        expect(page.get_by_label("Model", exact=True)).to_have_count(0)
        expect(page.get_by_role("textbox", name="Polecenie")).to_have_count(0)
        expect(page.get_by_text("Lokalny llama.cpp", exact=True)).to_have_count(0)
        assert not unexpected, unexpected
        assert not errors, errors


def check_browser_consent(browser, origin, width):
    with browser.new_context(viewport={"width": width, "height": 640}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(8000)
        revisions = [f"{i:032x}" for i in range(1, 9)]
        project = {"project_id": PROJECT, "name": "Projekt z przeglądarką", "access": {"state": "unknown"},
                   "set_cap_profiles": ["none", "read-only", "developer"]}
        snapshot = {"integration": {"state": "unknown"}, "projects": [project],
                    "active": {"state": "confirmed", "runs": []}, "capabilities": {"services_write": False}}
        shell = app_responses()
        mutations, unexpected, errors = [], [], []
        reply = None
        page.on("pageerror", lambda error: errors.append(str(error)))

        def observe(profile, revision, *, consent="off", effective="inactive", action=(), recovery=False):
            project["cap"] = {"profile": profile, "revision": revisions[revision],
                              "services": ["browser"] if profile == "developer" and consent == "on" else []}
            project["browser"] = {"consent": consent, "effective": effective, "supported": True, "set_consent": list(action)}
            project["access"] = {"state": "recovery_required" if recovery else "unknown"}
            project["set_cap_profiles"] = [] if recovery else ["none", "read-only", "developer"]

        def respond(route):
            request = route.request
            path = urlparse(request.url).path
            if (request.method, path) == ("GET", STATE):
                result = snapshot
            elif (request.method, path) == ("POST", ACCESS):
                mutations.append((request.post_data_json, request.header_value("x-csrf-token")))
                if reply is not None:
                    reply(route)
                    return
                route.fulfill(status=500, json={"ok": False})
                return
            elif path.startswith(("/api/ai/", "/api/paperclip/")):
                unexpected.append((request.method, path))
                route.fulfill(status=404, json={"ok": False})
                return
            else:
                result = shell.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        def accepted(route, profile, revision, drain, services=None):
            cap = {"profile": profile, "revision": revisions[revision]}
            if services is not None:
                cap["services"] = services
            route.fulfill(json={"ok": True, "result": {"state": "confirmed", "project_id": PROJECT,
                                                      "cap": cap, "drain": drain}})

        def assert_request(profile, revision, services=None):
            target = {"project_id": PROJECT, "profile": profile, "previous_revision": revisions[revision]}
            if services is not None:
                target["services"] = services
            assert mutations[-1] == (target, "panel-fixture")

        observe("developer", 0, action=("on",))
        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        integration = page.get_by_role("region", name="Integracja Paperclip", exact=True)
        access = page.get_by_role("region", name="Dostęp do projektu", exact=True)
        checkbox = access.get_by_role("checkbox", name="Zezwól na zarządzaną przeglądarkę", exact=True)
        saved = access.get_by_role("status").filter(has_text="Zapisana zgoda")
        effective = access.get_by_role("status").filter(has_text="Zaobserwowane użycie")
        apply = access.get_by_role("button", name="Zleć zmianę profilu", exact=True)
        enable = access.get_by_role("button", name="Zapisz zgodę na przeglądarkę", exact=True)
        disable = access.get_by_role("button", name="Cofnij zgodę na przeglądarkę", exact=True)
        rw = access.get_by_role("radio", name="Odczyt i zapis", exact=True)
        ro = access.get_by_role("radio", name="Tylko odczyt", exact=True)
        saved_cap = access.get_by_role("status").filter(has_text="Zapisany limit")

        # Unknown integration status permits first consent when the project is eligible.
        expect(checkbox).to_be_visible()
        checkbox.press("Space")
        expect(enable).to_be_enabled()

        def assert_browser_refused():
            expect(checkbox).to_have_count(0)
            expect(effective).to_have_count(0)
            expect(enable).to_have_count(0)
            expect(disable).to_have_count(0)
            page.keyboard.press("Enter")
            assert not mutations

        observe("developer", 0, effective="active", action=("on",))
        assert_browser_refused()
        snapshot["integration"] = {"state": "blocked", "reason": "disabled"}
        snapshot["admission"] = {"mode": "off", "revision": "c" * 32, "action": None}
        observe("developer", 0, action=("on",))
        expect(integration.get_by_text("Wstrzymane, zatrzymanie potwierdzone", exact=True)).to_be_visible()
        expect(integration.get_by_text("Brak aktywnych sesji", exact=True)).to_be_visible()
        expect(integration.get_by_text("Brak potwierdzenia połączenia", exact=True)).to_be_visible()
        expect(integration.get_by_role("status", name="Gotowość modeli")).to_contain_text("Stan nieznany")
        assert_browser_refused()

        # Even a server-advertised action cannot make a read-only cap eligible.
        snapshot["integration"] = {"state": "unknown"}
        snapshot["admission"]["mode"] = "open"
        observe("read-only", 0, action=("on",))
        expect(saved_cap).to_contain_text("Tylko odczyt")
        rw.press("Space")
        expect(checkbox).to_have_count(0)
        assert not mutations

        def promote(route):
            observe("developer", 1)
            accepted(route, "developer", 1, "not_required")

        reply = promote
        apply.press("Enter")
        expect(saved_cap).to_contain_text("Odczyt i zapis")
        expect(apply).to_be_disabled()
        expect(checkbox).to_have_count(0)
        assert_request("developer", 0)
        assert len(mutations) == 1

        observe("developer", 1, action=("on",))
        expect(checkbox).to_be_visible()
        expect(checkbox).not_to_be_checked()
        checkbox.press("Space")
        expect(checkbox).to_be_focused()
        expect(checkbox).to_be_checked()
        expect(saved).to_contain_text("Wyłączona")
        expect(effective).to_contain_text("Nieaktywne")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        observe("developer", 1)
        expect(checkbox).to_have_count(0)
        expect(enable).to_have_count(0)
        expect(apply).to_be_disabled()
        page.keyboard.press("Enter")
        assert len(mutations) == 1
        observe("developer", 1, action=("on",))
        expect(checkbox).not_to_be_checked()
        checkbox.press("Space")
        expect(enable).to_be_enabled()

        observe("developer", 2, action=("on",))
        expect(checkbox).not_to_be_checked()
        expect(enable).to_have_count(0)
        expect(disable).to_be_disabled()
        assert len(mutations) == 1

        def stale(route):
            observe("developer", 3, action=("on",))
            route.fulfill(status=409, json={"ok": False, "result": {"state": "stale", "project_id": PROJECT}})

        reply = stale
        checkbox.press("Space")
        enable.press("Enter")
        expect(integration.get_by_role("alert")).to_contain_text("Nie potwierdzono zgody")
        expect(checkbox).not_to_be_checked()
        assert_request("developer", 2, ["browser"])
        assert len(mutations) == 2

        def enable_saved(route):
            observe("developer", 4, consent="on", effective="unknown", action=("off",))
            accepted(route, "developer", 4, "not_required", ["browser"])

        reply = enable_saved
        checkbox.press("Space")
        enable.press("Enter")
        expect(saved).to_contain_text("Włączona")
        expect(effective).to_contain_text("Stan nieznany")
        expect(checkbox).to_be_checked()
        assert_request("developer", 3, ["browser"])
        project["browser"]["effective"] = "active"
        expect(effective.get_by_text("Aktywne", exact=True)).to_be_visible()

        def missing_drain(route):
            observe("developer", 4, consent="on", effective="unknown", action=("off",), recovery=True)
            accepted(route, "developer", 5, "not_required", [])

        reply = missing_drain
        checkbox.press("Space")
        disable.press("Enter")
        expect(integration.get_by_role("alert")).to_contain_text("Nie potwierdzono cofnięcia zgody")
        expect(access.get_by_role("alert")).to_contain_text("Wymagane odzyskanie")
        expect(saved).to_contain_text("Włączona")
        expect(effective).to_contain_text("Stan nieznany")
        expect(checkbox).to_be_checked()
        assert_request("developer", 4, [])

        def recovered(route):
            observe("developer", 5, action=("on",))
            accepted(route, "developer", 5, "confirmed", [])

        reply = recovered
        checkbox.press("Space")
        disable.press("Enter")
        expect(saved).to_contain_text("Wyłączona")
        expect(effective).to_contain_text("Nieaktywne")
        expect(checkbox).not_to_be_checked()
        expect(saved_cap).to_contain_text("Odczyt i zapis")
        assert_request("developer", 4, [])

        # Leaving Developer discards the browser draft and sends only the profile change.
        def downgrade(route):
            observe("read-only", 6)
            accepted(route, "read-only", 6, "confirmed")

        reply = downgrade
        checkbox.press("Space")
        expect(enable).to_be_enabled()
        ro.press("Space")
        expect(checkbox).to_have_count(0)
        expect(enable).to_have_count(0)
        apply.press("Enter")
        expect(saved_cap).to_contain_text("Tylko odczyt")
        expect(checkbox).to_have_count(0)
        assert_request("read-only", 5)
        assert len(mutations) == 6
        assert not unexpected, unexpected
        assert not errors, errors


def check_parallel_stop(browser, origin):
    with browser.new_page(service_workers="block") as page:
        page.set_default_timeout(8000)
        shell, held = app_responses(), []
        a = active_run(RUNS[0], can_stop=True)
        b = dict(active_run(RUNS[1], can_stop=True), project_id="c" * 32, session_id="d" * 32)
        runs = [a, b]

        def respond(route):
            path = urlparse(route.request.url).path
            if path == STOP:
                held.append(route)
                return
            result = shell.get(path, {})
            if path == STATE:
                result = {"integration": {"state": "unknown"}, "projects": [],
                          "active": {"state": "confirmed", "runs": runs}}
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        stop = page.get_by_role("button", name="Zatrzymaj sesję", exact=True)
        confirm = page.get_by_role("button", name="Potwierdź zatrzymanie", exact=True)
        expect(stop).to_have_count(2)
        stop.last.click()
        confirm.click()
        pending = page.get_by_text("Oczekiwanie na potwierdzenie zatrzymania.", exact=True)
        expect(pending).to_have_count(1)
        expect(stop).to_have_count(1)
        with page.expect_response(lambda r: urlparse(r.url).path == STATE):
            runs[1] = dict(b, state="stopping", can_stop=False)
        stop.click()
        confirm.click()
        expect(pending).to_have_count(2)
        expect(stop).to_have_count(0)
        runs.clear()
        for route, expected in zip(reversed(held), [a, b], strict=True):
            target = {key: expected[key] for key in ("project_id", "session_id", "run_id")}
            assert route.request.post_data_json == target
            route.fulfill(json={"ok": True, "result": dict(target, settlement="confirmed", outcome="stopped")})
        expect(page.get_by_text("Brak sesji agentów.", exact=True)).to_be_visible()


def check_stalled_refresh(browser, origin):
    with browser.new_context(viewport={"width": 320, "height": 640}, service_workers="block") as context:
        page = context.new_page()
        page.clock.install()
        shell = app_responses()
        project = {"project_id": PROJECT, "name": "Przeglądarka", "access": {"state": "unknown"},
                   "cap": {"profile": "developer", "revision": "a" * 32, "services": []}, "set_cap_profiles": ["developer"],
                   "browser": {"consent": "off", "effective": "inactive", "supported": True, "set_consent": ["on"]}}
        snapshot = {"integration": {"state": "verified"}, "projects": [project],
                    "active": {"state": "confirmed", "runs": [active_run(RUNS[0], can_stop=True)]}}
        reads, mutations, held = [], [], []
        stall = False
        intercept_marker = "Paperclip refresh intercepted by the stalled-read fixture"

        def respond(route):
            request = route.request
            path = urlparse(request.url).path
            if path == STATE:
                reads.append(request)
                if stall:
                    held.append(route)
                    page.evaluate("message => console.debug(message)", intercept_marker)
                    return
                result = snapshot
            elif path.startswith("/api/paperclip/admin/") and request.method == "POST":
                mutations.append(request)
                result = {}
            else:
                result = shell.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        integration = page.get_by_role("region", name="Integracja Paperclip", exact=True)
        checkbox = page.get_by_role("checkbox", name="Zezwól na zarządzaną przeglądarkę", exact=True)
        checkbox.press("Space")
        expect(checkbox).to_be_checked()
        stop = page.get_by_role("button", name="Zatrzymaj sesję", exact=True)
        dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?", exact=True)
        stop.focus()
        page.keyboard.press("Enter")
        expect(dialog.get_by_text(RUNS[0], exact=True)).to_be_visible()

        page.clock.pause_at(page.evaluate("Date.now() + 500"))
        initial_reads = len(reads)
        stall = True
        # The route callback travels over Chromium's protocol independently of the clock.
        with page.expect_console_message(predicate=lambda message: message.text == intercept_marker):
            page.clock.run_for(2000)
        assert len(reads) == initial_reads + 1 and len(held) == 1
        stalled_request = held[0].request
        page.clock.fast_forward(5000)
        assert stalled_request.failure is None
        expect(integration.get_by_text("Stan połączenia i blokady niedostępny.", exact=True)).to_be_visible()
        expect(dialog).to_have_count(0)
        expect(stop).to_have_count(0)
        expect(checkbox).to_have_count(0)
        page.keyboard.press("Enter")
        assert not mutations

        # Advance the deadline, then wait for the failure of this exact intercepted request.
        with page.expect_event("requestfailed", predicate=lambda request: request == stalled_request):
            page.clock.fast_forward(10000)
        assert stalled_request.failure and len(reads) == initial_reads + 1
        held[0].abort()
        assert not mutations

        # Timeout rejection schedules the retry asynchronously. Give the retry timer
        # running time and wait for the actual response before checking the UI.
        stall = False
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.ok):
            page.clock.resume()
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_be_visible()
        expect(stop).to_be_visible()
        expect(dialog).to_have_count(0)
        expect(checkbox).to_be_visible()
        expect(checkbox).not_to_be_checked()
        assert not mutations

        # A hidden tab must not keep polling or reuse the last Stop target on return.
        stop.press("Enter")
        expect(dialog.get_by_text(RUNS[0], exact=True)).to_be_visible()
        page.clock.pause_at(page.evaluate("Date.now() + 500"))
        def visibility(hidden):
            page.evaluate("""hidden => {
                Object.defineProperty(document, 'hidden', { value: hidden, configurable: true })
                document.dispatchEvent(new Event('visibilitychange'))
            }""", hidden)

        visibility(True)
        count = len(reads)
        page.clock.run_for(12500)
        expect(dialog).to_have_count(0)
        expect(stop).to_have_count(0)
        assert len(reads) == count, 'Hidden AI tab polled Paperclip state'
        snapshot["active"]["runs"] = [active_run(RUNS[2], can_stop=True)]
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.ok):
            visibility(False)
        expect(page.get_by_text(RUNS[2], exact=True)).to_be_visible()
        expect(page.get_by_text(RUNS[0], exact=True)).to_have_count(0)
        expect(dialog).to_have_count(0)
        assert len(reads) == count + 1 and not mutations

        # Suspend during an outstanding read. Its abort must not start a second timer.
        stall = True
        with page.expect_console_message(predicate=lambda message: message.text == intercept_marker):
            page.clock.run_for(2000)
        assert len(held) == 2
        with page.expect_event("requestfailed", predicate=lambda request: request == held[1].request):
            visibility(True)
        held[1].abort()
        expect(stop).to_have_count(0)
        snapshot["active"]["runs"] = []
        snapshot["admission"] = {"mode": "open", "revision": "b" * 32, "action": "disable"}
        project["native_grant"] = "inactive"
        stall = False
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.ok):
            visibility(False)
        expect(integration.get_by_text("Brak aktywnych sesji", exact=True)).to_be_visible()
        with page.expect_response(lambda response: urlparse(response.url).path == STATE and response.ok):
            page.clock.run_for(2000)
        assert len(reads) == count + 4 and not mutations
        page.clock.resume()

        # Even an unchanged revision must not reopen an old confirmation.
        activate = page.get_by_role("button", name="Aktywuj przydział Paperclip", exact=True)
        grant = page.get_by_role("alertdialog", name="Aktywować przydział dla Przeglądarka?", exact=True)
        activate.press("Enter")
        expect(grant).to_be_visible()
        visibility(True)
        expect(grant).to_have_count(0)
        visibility(False)
        expect(activate).to_be_visible()
        expect(grant).to_have_count(0)
        block = page.get_by_role("button", name="Zablokuj lokalnie i zatrzymaj sesje", exact=True)
        block.press("Enter")
        expect(page.get_by_role("alertdialog")).to_be_visible()
        visibility(True)
        expect(page.get_by_role("alertdialog")).to_have_count(0)
        visibility(False)
        expect(block).to_be_visible()
        expect(page.get_by_role("alertdialog")).to_have_count(0)
        assert not mutations


def check_settings(browser, origin):
    # Untrusted settings must not enable recovery or change the fixed panel link.
    with browser.new_context(viewport={"width": 320, "height": 450}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(8000)
        shell = app_responses()
        forbidden_posts = []

        def respond(route):
            request = route.request
            path = urlparse(request.url).path
            if request.method == "POST" and path.startswith("/api/paperclip/"):
                forbidden_posts.append(path)
                route.fulfill(status=403, json={"ok": False})
                return
            result = shell.get(path, {})
            if path == STATE:
                result = {"integration": {"state": "unknown"}, "projects": [],
                          "active": {"state": "confirmed", "runs": []},
                          "settings": {"account_url": "https://invalid.test/", "password_recovery": True,
                                       "login_alias": True}}
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        integration = page.get_by_role("region", name="Integracja Paperclip", exact=True)
        expect(integration).to_be_visible()
        expect(integration.get_by_role("button", name="Ustawienia", exact=True)).to_have_count(0)
        recovery = "Odzyskiwanie konta Paperclip"
        opener = page.get_by_role("button", name=recovery, exact=True)
        expect(opener).to_have_count(0)
        expect(page.get_by_role("region", name="Dostęp do projektu", exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="Sesje agentów", exact=True)).to_be_visible()
        page.goto(origin.rstrip("/") + "/#/settings/access")
        expect(page.get_by_role("button", name="Dostęp", exact=True)).to_have_attribute("aria-pressed", "true")
        unavailable = "Odzyskiwanie konta Paperclip jest niedostępne w tej instalacji."
        expect(page.get_by_text(unavailable, exact=True)).to_be_visible()
        dialog = page.get_by_role("dialog", name=recovery, exact=True)
        close = dialog.get_by_role("button", name="Zamknij", exact=True)
        expect(dialog).to_have_count(0)
        opener.focus()
        page.keyboard.press("Enter")
        expect(dialog).to_be_visible()
        expect(close).to_be_focused()
        expect(dialog.get_by_text(unavailable, exact=True)).to_be_visible()
        expect(dialog.get_by_role("region", name="Organizacja Paperclip", exact=True)).to_be_visible()
        expect(dialog.get_by_role("combobox")).to_have_count(0)
        expect(dialog.locator("form,input")).to_have_count(0)
        expect(dialog.get_by_role("button")).to_have_count(1)
        link = dialog.get_by_role("link", name=re.compile(r"Otwórz panel Paperclip"))
        expect(link).to_have_attribute("href", "https://paperclip.local/")
        expect(link).to_have_attribute("rel", "noopener noreferrer")
        expect(link).to_have_attribute("target", "_blank")
        assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(opener).to_be_focused()
        opener.tap()
        expect(dialog).to_be_visible()
        close.tap()
        expect(dialog).to_have_count(0)
        expect(opener).to_be_focused()
        assert not forbidden_posts


def check_owner_recovery(browser, origin):
    # All credentials and responses in this scenario are test literals.
    with browser.new_context(viewport={"width": 320, "height": 520}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(8000)
        shell = app_responses()
        requests = []
        pending_responses = []
        supplied = {"email": "fixture@example.test", "new_password": "fixture-new-only",
                    "devstack_password": "fixture-current-only"}

        def respond(route):
            request = route.request
            captured = urlparse(request.url)
            if request.method == 'POST' and captured.path == RECOVER_OWNER:
                requests.append((request.post_data_json == supplied,
                                 request.headers.get('x-csrf-token') == 'panel-fixture', bool(captured.query)))
                if len(requests) == 1:
                    route.fulfill(status=401, json={"ok": False, "error": "fixture raw authentication response"})
                elif len(requests) == 2:
                    route.fulfill(json={"ok": True, "result": {"state": "confirmed", "email": supplied['email']}})
                else:
                    pending_responses.append(route)
                return
            result = shell.get(captured.path, {})
            if captured.path == STATE:
                result = {"integration": {"state": "unknown"}, "projects": [],
                          "active": {"state": "confirmed", "runs": []}, "owner_recovery_available": True}
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/settings/access")
        expect(page.get_by_text("Odzyskiwanie konta Paperclip jest dostępne.", exact=True)).to_be_visible()
        recovery = "Odzyskiwanie konta Paperclip"
        opener = page.get_by_role("button", name=recovery, exact=True)
        opener.press("Enter")
        dialog = page.get_by_role("dialog", name=recovery, exact=True)
        email = dialog.get_by_label("Alias logowania Paperclip (adres e-mail)", exact=True)
        new = dialog.get_by_label("Nowe hasło Paperclip", exact=True)
        confirm = dialog.get_by_label("Powtórz nowe hasło Paperclip", exact=True)
        current = dialog.get_by_label("Aktualne hasło administratora DevStack", exact=True)
        submit = dialog.get_by_role("button", name="Ustaw nowe dane logowania", exact=True)

        def fill(confirmation):
            email.fill(supplied['email'])
            new.fill(supplied['new_password'])
            confirm.fill(confirmation)
            current.fill(supplied['devstack_password'])

        for field in (email, new, confirm, current):
            expect(field).to_have_value("")
        for field in (new, confirm, current):
            expect(field).to_have_attribute("type", "password")
        fill("fixture-wrong-confirmation")
        native = dialog.locator("form")
        expect(native).to_have_attribute("method", "post")
        assert native.evaluate("form => !form.hasAttribute('action') && [...new FormData(form)].length === 0")
        assert native.locator("input[name],button[formaction],button[formmethod]").count() == 0
        submit.press("Enter")
        expect(dialog.get_by_text("Nowe hasła Paperclip nie są identyczne.", exact=True)).to_be_visible()
        assert not requests
        confirm.fill(supplied['new_password'])
        with page.expect_response(lambda response: urlparse(response.url).path == RECOVER_OWNER):
            submit.press("Enter")
        expect(dialog.get_by_role("alert").filter(has_text="Nie potwierdzono ponownej autoryzacji DevStack.")).to_be_visible()
        expect(dialog.get_by_text("fixture raw authentication response", exact=True)).to_have_count(0)
        for field in (email, new, confirm, current):
            expect(field).to_have_value("")
        fill(supplied['new_password'])
        with page.expect_response(lambda response: urlparse(response.url).path == RECOVER_OWNER):
            submit.press("Enter")
        expect(dialog.get_by_role("alert").filter(has_text="Nie udało się potwierdzić wyniku. Nie ponawiaj resetu")).to_be_visible()
        expect(dialog.get_by_text(supplied['email'], exact=False)).to_have_count(0)
        for field in (email, new, confirm, current):
            expect(field).to_have_value("")
        fill(supplied['new_password'])
        with page.expect_request(lambda request: urlparse(request.url).path == RECOVER_OWNER):
            submit.tap()
        expect(dialog.get_by_text("Trwa potwierdzanie zmiany.", exact=True)).to_be_visible()
        expect(submit).to_be_disabled()
        expect(new).to_have_value("")
        assert len(pending_responses) == 1
        pending_responses[0].fulfill(json={"ok": True, "result": {"state": "confirmed"}})
        expect(dialog.get_by_role("status").filter(has_text="Zaloguj się ponownie w Paperclip")).to_be_visible()
        assert requests == [(True, True, False)] * 3
        for field in (email, new, confirm, current):
            expect(field).to_have_value("")
        fill(supplied['new_password'])
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        opener.press("Enter")
        for field in (email, new, confirm, current):
            expect(field).to_have_value("")
        assert len(requests) == 3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Origin serving the implemented Paperclip panel")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        for width in (320, 360):
            check_panel(browser, args.origin, width)
            print(f"PASS Paperclip panel contract at {width}px, including replacement, exact Stop and revoke")
            check_browser_consent(browser, args.origin, width)
            print(f"PASS Paperclip browser consent at {width}px, including keyboard, revisions, drain and downgrade")
        check_settings(browser, args.origin)
        print("PASS Access settings keyboard and touch, exact local link and no administrative mutations")
        check_owner_recovery(browser, args.origin)
        print("PASS Access settings owner form, non-echoing exact receipt and clearing")
        check_parallel_stop(browser, args.origin)
        print("PASS independent Stop while another native receipt is pending")
        check_stalled_refresh(browser, args.origin)
        print("PASS stalled refresh expires the open Stop dialog, aborts the hung read and recovers without a mutation")


if __name__ == "__main__":
    main()
