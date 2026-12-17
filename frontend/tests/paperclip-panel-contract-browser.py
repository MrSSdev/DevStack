"""Exercise the real Paperclip panel with backend replies intercepted in the test browser."""

import argparse
import re
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


STATE = "/api/paperclip/admin/state"
ACCESS = "/api/paperclip/admin/access"
STOP = "/api/paperclip/admin/stop"
ORGANIZATIONS = "/api/paperclip/admin/organizations"
AGENT_SETUP = "/api/paperclip/admin/agent-setup"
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
        "/api/extensions": [{"id": "local-ai", "menu": {"label": "Paperclip", "icon": "paperclip", "order": 90}}],
        "/api/notifications/poll": {"items": [], "unread": 0, "categories": [], "push_categories": []},
    }


def check_organizations(browser, origin, width, theme):
    with browser.new_context(viewport={"width": width, "height": 640}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(6000)
        errors, reads, changes, unexpected = [], [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        shell = app_responses()
        shell["/api/state"]["preferences"]["theme"] = theme
        shell[STATE] = {"integration": {"state": "unknown"}, "projects": [],
                        "active": {"state": "confirmed", "runs": []}}
        row = {"id": RUNS[1], "name": "Firma", "prefix": "BBB", "revision": "b" * 64,
               "active": True, "source": "none", "mapped": False}
        directory = {"state": "ready", "revision": "c" * 64, "companies": [
            {**row, "id": RUNS[0], "prefix": "AAA", "source": "project", "mapped": True},
            row, {**row, "id": RUNS[2], "prefix": "CCC", "source": "default"}]}
        outcome = "stale"

        def respond(route):
            request = route.request
            url = urlparse(request.url)
            if url.path == ORGANIZATIONS and not url.query and request.method == "GET":
                reads.append(request.url)
                result = directory
            elif url.path == ORGANIZATIONS and not url.query and request.method == "POST":
                changes.append((request.post_data_json, request.header_value("x-csrf-token")))
                result = {"state": outcome}
            else:
                if (url.path.startswith(("/api/paperclip/", "/api/ai/")) and (request.method, url.path) != ("GET", STATE)
                        or request.method == "POST" and not url.path.startswith("/api/notifications/")):
                    unexpected.append((request.method, url.path))
                result = shell.get(url.path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        title = "Organizacje DevStack Native"
        toggle = page.get_by_text(title, exact=True)
        section = page.get_by_role("region", name=title, exact=True)
        dialog = page.get_by_role("dialog")
        attach = section.get_by_role("button", name="Podłącz Firma · BBB", exact=True)
        refresh = section.get_by_role("button", name="Odśwież organizacje")
        expect(toggle).to_be_visible()
        assert not reads
        toggle.tap()
        expect(attach).to_be_visible()
        expect(section.get_by_text("Przez projekt", exact=True)).to_be_visible()
        expect(section.get_by_text("Domyślna", exact=True)).to_be_visible()
        expect(section.get_by_role("button")).to_have_count(2)
        attach.tap()
        expect(dialog).to_contain_text("Firma · BBB")
        expect(dialog).to_contain_text("nie daje dostępu do plików projektu")
        expect(dialog).to_contain_text("nie aktywuje agenta")
        expect(dialog).to_contain_text("nie zmienia kreatora Paperclip")
        dialog.get_by_role("button", name="Anuluj").tap()
        expect(dialog).to_have_count(0)
        assert len(reads) == 1 and not changes

        def recorded(action, company_revision, revision):
            return ({"action": action, "company": RUNS[1], "company_revision": company_revision * 64,
                     "revision": revision * 64}, "panel-fixture")

        attach.tap()
        row["revision"], directory["revision"] = "d" * 64, "e" * 64
        dialog.get_by_role("button", name="Potwierdź podłączenie").tap()
        expect(section.get_by_role("alert")).to_contain_text("zmieniły się")
        expect(attach).to_be_visible()
        assert changes == [recorded("attach", "b", "c")]
        attach.tap()
        outcome = "confirmed"
        row["source"] = "manual"
        dialog.get_by_role("button", name="Potwierdź podłączenie").tap()
        expect(section.get_by_text("Podłączono Firma · BBB.", exact=True)).to_be_visible()
        expect(section.get_by_role("button", name="Odłącz Firma · BBB")).to_be_visible()
        assert changes[-1] == recorded("attach", "d", "e")

        # Revocation remains possible if only the local record can be read.
        row.update(active=False, prefix="ID-1234abcd", name="Organizacja niedostępna")
        directory.update(localOnly=True, companies=[row], revision="f" * 64)
        refresh.tap()
        expect(section).to_contain_text("Widoczne są tylko lokalne połączenia.")
        detach = section.get_by_role("button", name="Odłącz Organizacja niedostępna · ID-1234abcd")
        detach.tap()
        expect(dialog).to_contain_text("ID-1234abcd")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        outcome = "busy"
        dialog.get_by_role("button", name="Potwierdź odłączenie").tap()
        expect(section.get_by_role("alert")).to_contain_text("Sprawdź sesje")
        detach.tap()
        directory["companies"] = []
        outcome = "confirmed"
        dialog.get_by_role("button", name="Potwierdź odłączenie").tap()
        expect(section.get_by_text("Brak lokalnych połączeń.", exact=True)).to_be_visible()
        assert len(changes) == 4 and changes[2:] == [recorded("detach", "d", "f")] * 2
        assert len(reads) == 6 and not unexpected and not errors, (reads, unexpected, errors)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def check_agent_setup(browser, origin, width, theme):
    with browser.new_context(viewport={"width": width, "height": 610}, is_mobile=True, has_touch=True,
                             service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(7000)
        errors, requests, held = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        shell = app_responses()
        shell["/api/state"]["preferences"]["theme"] = theme
        shell[STATE] = {"integration": {"state": "unknown"}, "projects": [],
                        "active": {"state": "confirmed", "runs": []}}
        company, other, agent = RUNS
        row = {"id": company, "name": "Firma", "prefix": "AAA", "source": "manual",
               "active": True, "mapped": False, "revision": "a" * 64}
        shell[ORGANIZATIONS] = {"state": "ready", "revision": "b" * 64, "companies": [
            row, {**row, "id": other, "prefix": "BBB", "source": "project", "mapped": True},
            {**row, "id": agent, "prefix": "CCC", "source": "none"},
            {**row, "id": "40000000-0000-4000-8000-000000000004", "prefix": "DDD", "active": False}]}
        draft = {"id": agent, "name": "Tester", "role": "qa"}
        first = {"label": "Zespół", "mode": "shared", "target": "1" * 64, "revision": "2" * 64}
        second = {"label": "Konto prywatne", "mode": "delegated", "target": "3" * 64, "revision": "4" * 64}
        preview = {"state": "preview", "name": "Tester", "role": "qa", "model": "model-test",
                   "approval": False, "bound": False, "choices": [first, second]}
        statuses = iter(["verifying", "ready", "paused", "approval"])

        def respond(route):
            req = route.request
            path = urlparse(req.url).path
            if path == AGENT_SETUP and req.method == "POST":
                body = req.post_data_json
                requests.append((body, req.header_value("x-csrf-token")))
                if body == {"action": "list", "company": other}:
                    held.append(route)
                    return
                if body["action"] == "list":
                    result = {"state": "drafts", "drafts": [draft]}
                elif body["action"] == "preview":
                    result = preview
                elif body["action"] == "status":
                    result = {"state": next(statuses, "unexpected")}
                elif body["action"] == "finish" and preview["approval"]:
                    result = {"state": "approval_missing"}
                else:
                    route.abort()
                    return
            else:
                if (path.startswith("/api/paperclip/") and (req.method != "GET" or path not in (STATE, ORGANIZATIONS))
                        or req.method == "POST" and not path.startswith("/api/notifications/")):
                    errors.append((req.method, path))
                result = shell.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        title = "Dokończ konfigurację agenta"
        section = page.get_by_role("region", name=title)
        dialog = page.get_by_role("dialog")
        toggle = page.get_by_text(title, exact=True)
        toggle.tap()
        organizations = section.get_by_role("combobox", name="Organizacja")
        drafts = section.get_by_role("combobox", name="Szkic agenta")
        accounts = section.get_by_role("combobox", name="Subskrypcja OpenAI")
        review = section.get_by_role("button", name="Sprawdź i potwierdź")
        expect(organizations.locator("option")).to_have_count(3)
        assert not requests
        with page.expect_request(lambda req: urlparse(req.url).path == AGENT_SETUP):
            organizations.select_option(other)
        organizations.select_option(company)
        expect(drafts).to_be_visible()
        held[0].fulfill(json={"ok": True, "result": {"state": "drafts", "drafts": []}})
        drafts.select_option(agent)
        expect(review).to_be_disabled()
        expect(accounts).to_have_value("")
        accounts.select_option(second["target"])
        review.tap()
        for text in ("Firma · AAA", "Tester", "qa", "model-test", "Konto prywatne", "zamknij", "nie tworzy zadań"):
            expect(dialog).to_contain_text(text)
        dialog.get_by_role("button", name="Anuluj").tap()
        expect(dialog).to_have_count(0)
        assert [body["action"] for body, _ in requests] == ["list", "list", "preview"]
        review.tap()
        dialog.get_by_role("button", name="Potwierdź zatrudnienie").tap()
        expect(section).to_contain_text("Nie udało się potwierdzić")
        expect(section).to_contain_text("Paperclip sprawdza model")
        expect(section).to_contain_text("Paperclip potwierdził gotowość agenta")
        expect(section.get_by_role("link")).to_have_attribute("href", f"https://paperclip.local/AAA/agents/{agent}")
        toggle.tap()
        toggle.tap()
        section.get_by_role("button", name="Sprawdź stan", exact=True).tap()
        expect(section).to_contain_text("Agent jest wstrzymany")
        status = {"action": "status", "company": company, "agent": agent, "target": second["target"]}
        assert [body for body, _ in requests[2:]] == [
            {"action": "preview", "company": company, "agent": agent},
            {**status, "action": "finish", "revision": second["revision"]}, status, status, status]

        fixed = {**first, "mode": "responsible_user"} if width == 320 else first
        preview.update(approval=True, bound=True, choices=[fixed])
        section.get_by_role("button", name="Wróć do szkiców").tap()
        organizations.select_option(company)
        drafts.select_option(agent)
        expect(section).to_contain_text("Przypisana subskrypcja")
        expect(accounts).to_have_count(0)
        review.tap()
        expect(dialog).to_contain_text("DevStack nie zatwierdzi")
        if fixed["mode"] == "responsible_user":
            expect(dialog).to_contain_text("domyślna użytkownika")
            expect(dialog).to_contain_text("Przy zmianie tego ustawienia może użyć innego konta.")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        dialog.get_by_role("button", name="Wyślij do zatwierdzenia").tap()
        expect(section).to_contain_text("Nie twórz drugiego agenta.")
        expect(section).to_contain_text("czeka na zatwierdzenie")
        assert requests[-2][0] == {**status, "action": "finish", "target": first["target"], "revision": first["revision"]}
        assert requests[-1][0] == {**status, "target": first["target"]}
        assert len(requests) == 11 and all(csrf == "panel-fixture" for _, csrf in requests) and not errors, (requests, errors)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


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
        directory_reads = []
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
            elif (request.method, path) == ("GET", "/api/paperclip/admin/projects"):
                directory_reads.append(request.url)
                result = {"state": "ready", "companies": [
                    {"id": RUNS[i], "name": "Firma", "prefix": prefix, "revision": "c" * 64}
                    for i, prefix in enumerate(("AAA", "BBB"))]}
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
        sessions = page.get_by_role("region", name="Sesje wykonawcze", exact=True)
        dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?", exact=True)
        stop = sessions.get_by_role("button", name="Zatrzymaj sesję", exact=True)
        confirm_stop = dialog.get_by_role("button", name="Potwierdź zatrzymanie", exact=True)
        expect(integration.get_by_text("Stan połączenia i blokady niedostępny.", exact=True)).to_be_visible()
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
        expect(integration.get_by_text("Zablokowane", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wstrzymane, zatrzymanie potwierdzone", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Brak aktywnych sesji.", exact=True)).to_be_visible()
        expect(stop).to_have_count(0)

        # A fresh install has an open local gate but no enrolled integration.
        snapshot["admission"]["mode"] = "open"
        expect(integration.get_by_text("Brak lokalnej blokady", exact=True)).to_be_visible()
        expect(integration.get_by_text("Zablokowane", exact=True)).to_be_visible()
        snapshot["integration"] = {"state": "unknown"}
        snapshot["active"] = {"state": "unknown"}
        project["cap"] = {"profile": "developer", "revision": "stored-rw"}
        project["access"] = {"state": "unknown"}
        expect(integration.get_by_text("Brak lokalnej blokady", exact=True)).to_be_visible()
        expect(integration.get_by_text("Niepotwierdzone", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Stan nieznany", exact=True)).to_be_visible()
        expect(sessions.get_by_text("Brak aktywnych sesji.", exact=True)).to_have_count(0)
        expect(stop).to_have_count(0)

        connection = integration.get_by_role("status", name="Połączenie wykonawcze Paperclip")
        snapshot["active"] = {"state": "confirmed", "runs": []}
        expect(connection).to_contain_text("Brak potwierdzenia połączenia")
        snapshot["integration"]["channel"] = "recent"
        expect(connection).to_contain_text("Kanał ostatnio potwierdzony")
        expect(integration.get_by_role("status", name="Gotowość modeli")).to_have_count(0)
        help_toggle = integration.get_by_text("Połączenia z modelami w Paperclip", exact=True)
        personal = integration.get_by_role("link", name="Połącz osobistą subskrypcję OpenAI")
        catalog = integration.get_by_role("link", name="Dostawcy modeli w Paperclip")
        expect(personal).not_to_be_visible()
        assert not directory_reads
        help_toggle.click()
        selection = integration.get_by_role("combobox", name="Organizacja Paperclip")
        expect(selection).to_have_value("")
        expect(personal).to_have_count(0)
        expect(catalog).to_have_count(0)
        selection.select_option(label="Firma · BBB")
        expect(catalog).to_have_attribute("href", "https://paperclip.local/BBB/apps/category/ai")
        expect(catalog).to_have_attribute("target", "_blank")
        expect(catalog).to_have_attribute("rel", "noopener noreferrer")
        expect(personal).to_have_attribute("href", "https://paperclip.local/BBB/apps/connect?source=openai&identity=user")
        expect(personal).to_have_attribute("target", "_blank")
        expect(integration.get_by_text("Change → Just agents I pick", exact=True)).to_be_visible()
        assert len(directory_reads) == 1
        expect(personal).to_have_attribute("rel", "noopener noreferrer")
        selection.select_option(label="Firma · AAA")
        expect(catalog).to_have_attribute("href", "https://paperclip.local/AAA/apps/category/ai")
        expect(personal).to_have_attribute("href", "https://paperclip.local/AAA/apps/connect?source=openai&identity=user")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        selection.select_option(value="")
        expect(catalog).to_have_count(0)
        expect(personal).to_have_count(0)
        help_toggle.click()
        expect(integration.get_by_text("Brak aktywnych sesji", exact=True)).to_be_visible()
        expect(stop).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        snapshot["integration"]["channel"] = True
        expect(connection).to_contain_text("Brak potwierdzenia połączenia")
        snapshot["integration"] = {"state": "verified"}
        expect(sessions.get_by_text("Brak aktywnych sesji.", exact=True)).to_be_visible()
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_have_count(0)

        snapshot["admission"]["mode"] = "draining"
        snapshot["active"]["runs"] = [{**active_run(RUNS[0], can_stop=False), "profile": "read-only",
                                       "executor": "native_runner"}]
        project["cap"] = None
        expect(integration.get_by_text("Wykonanie potwierdzone", exact=True)).to_be_visible()
        expect(connection).to_contain_text("Potwierdzone dla aktywnej sesji")
        expect(integration.get_by_text("Wstrzymane, zatrzymanie niepotwierdzone", exact=True)).to_be_visible()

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
        expect(sessions.get_by_role("heading", name="Sesje wykonawcze", exact=True)).to_be_focused()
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

        expect(page.get_by_role("button", name=re.compile("awaryjn|wyślij do modelu", re.I))).to_have_count(0)
        expect(page.get_by_label("Model", exact=True)).to_have_count(0)
        expect(page.get_by_role("textbox", name="Polecenie")).to_have_count(0)
        expect(page.get_by_text("Lokalny llama.cpp", exact=True)).to_have_count(0)
        expect(access).to_have_count(0)
        assert not grant_changes
        assert not unexpected, unexpected
        assert not errors, errors


def check_history_retry(browser, origin):
    with browser.new_page(service_workers="block") as page:
        page.clock.install()
        shell = app_responses()
        shell[STATE] = {"integration": {"state": "verified"}, "projects": [],
                        "active": {"state": "confirmed", "runs": [active_run(RUNS[0], can_stop=True)]}}
        statuses, reads, stops = [], [], []

        def respond(route):
            request = route.request
            url = urlparse(request.url)
            if url.path == STATE and url.query == "view=history":
                assert request.method == "GET"
                status = statuses.pop(0) if statuses else 200
                reads.append(status)
                if status == 200:
                    route.fulfill(json={"ok": True, "result": {"sessions": []}})
                    return
            elif url.path == STOP:
                stops.append(request.post_data_json)
                status = 503
            else:
                route.fulfill(json={"ok": True, "result": shell.get(url.path, {})})
                return
            route.fulfill(status=status, json={"ok": False, "error": "Stan Paperclip jest niedostępny."})

        page.route("**/api/**", respond)
        page.goto(origin.rstrip("/") + "/#/extensions/local-ai")
        page.get_by_role("button", name="Historia", exact=True).press("Enter")
        refresh = page.get_by_role("button", name="Odśwież historię")
        empty = page.get_by_text("Brak zakończonych sesji.", exact=True)
        unknown = page.get_by_text("Nie można potwierdzić historii sesji.", exact=True)
        expect(empty).to_be_visible()
        reads.clear()
        statuses.extend([503, 200])
        refresh.press("Enter")
        expect(empty).to_be_visible()
        assert reads == [503, 200]
        for failures in ([503, 503], [403]):
            reads.clear()
            statuses.extend(failures)
            refresh.press("Enter")
            expect(unknown).to_be_visible()
            expect(empty).to_have_count(0)
            assert reads == failures

        # Leave history during the retry delay. A 503 on Stop must never replay it.
        reads.clear()
        statuses.append(503)
        page.clock.pause_at(page.evaluate("Date.now() + 500"))
        with page.expect_event("requestfinished", predicate=lambda request: request.url.endswith(STATE + "?view=history")):
            refresh.press("Enter")
        page.clock.run_for(50)
        page.get_by_role("button", name="Aktywne", exact=True).press("Enter")
        page.get_by_role("button", name="Zatrzymaj sesję", exact=True).press("Enter")
        page.get_by_role("button", name="Potwierdź zatrzymanie", exact=True).press("Enter")
        integration = page.get_by_role("region", name="Integracja Paperclip", exact=True)
        expect(integration.get_by_role("alert")).to_contain_text(f"Nie potwierdzono zatrzymania uruchomienia {RUNS[0]}")
        page.clock.fast_forward(12000)
        assert reads == [503]
        assert stops == [{"project_id": PROJECT, "session_id": SESSION, "run_id": RUNS[0]}]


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
        expect(page.get_by_text("Brak aktywnych sesji.", exact=True)).to_be_visible()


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
        assert len(reads) == count, 'Hidden Paperclip tab polled Paperclip state'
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
        block = page.get_by_role("button", name="Zablokuj i zatrzymaj sesje", exact=True)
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
        expect(page.get_by_role("region", name="Dostęp do projektu", exact=True)).to_have_count(0)
        expect(page.get_by_role("region", name="Sesje wykonawcze", exact=True)).to_be_visible()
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


def check_projects(browser, origin, width, theme):
    import json
    from pathlib import Path
    from urllib.parse import parse_qs

    cards = json.loads((Path(__file__).resolve().parents[2] /
                        "extensions/devstack-tools/project-cards.json").read_text())["cards"]
    shell = app_responses()
    shell["/api/extensions"].append({"id": "qwen", "menu": {"label": "Qwen", "icon": "cpu", "order": 91}})
    local = {"slug": "demo", "name": "Demo", "path": "/projects/demo", "webroot": "public", "engine": "laravel",
             "domain": "demo.test", "https": True, "local_mail": False, "database": False, "engine_status": "ready"}
    shell["/api/services/status"] = {"mailpit": "active", "services": {}, "managed_services": [],
                                      "service_action_pending": False}
    shell["/api/state"].update(projects=[local], preferences={"theme": theme}, engine_access_allowed=True, mailpit="active",
        engines={"laravel": {"label": "Laravel", "default_option": "none", "option_label": "Starter",
            "webroot": "public", "database_options": [{"id": "sqlite", "label": "SQLite"},
                                                      {"id": "mariadb", "label": "MariaDB"}]}})
    shell["/api/engines/laravel"] = {"installed": "1.0", "starter_kits": [{"id": "none", "label": "Blade"}],
                                   "installer_options": []}
    shell["/api/qwen"] = {"state": "ready", "models": ["Model testowy"], "slots": {"busy": 1, "total": 1}}
    extension = {"id": "devstack-tools", "build": "test", "cards": cards, "automatic": True,
                 "local_mail": False, "mailpit": "active", "tools": [
                     {"id": name, "ready": True, "installed": True}
                     for name in ("playwright-test", "playwright-cli", "devstack-mail")],
                 "instructions": [], "project": {"id": PROJECT, "automatic": True, "status": "linked",
                    "conflicts": [], "manual": [], "results": {}, "wanted": {}}}
    companies = [{"id": rid, "prefix": f"OR{i}", "name": f"Firma {i}", "revision": str(i) * 64}
                 for i, rid in enumerate(RUNS[:2])]
    row = {"id": RUNS[2], "name": "Istniejący", "revision": "4" * 64}
    state = {"state": "ready", "revision": "a" * 64, "companies": companies, "gate": "open", "eligible": True,
             "supported": ["dependencies", "browser", "private_mail", "mariadb"]}
    mutations, errors, project_reads = [], [], []
    installed = True
    with browser.new_context(viewport={"width": width, "height": 720}, is_mobile=True, has_touch=True,
                             color_scheme=theme, service_workers="block") as context:
        page = context.new_page()
        page.clock.install()
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            request = route.request
            url = urlparse(request.url)
            result = shell.get(url.path, {})
            if url.path.startswith("/api/extensions/project-cards"):
                result = {"extensions": [extension] if installed else []}
            if url.path == "/api/paperclip/admin/projects":
                query = parse_qs(url.query)
                company = query.get("company", [state.get("company")])[0]
                result = dict(state, selected=company, projects=[row] if company == RUNS[1] else [])
                if "company" not in query and state.get("remote") and state["remote"] != row["id"]:
                    result["state"] = "missing"
                if "slug" in query:
                    assert query["slug"] == ["demo"]
                    project_reads.append(request.url)
                    result.update(project_id=PROJECT)
            if request.method == "POST" and not url.path.startswith("/api/notifications/"):
                assert request.header_value("x-csrf-token") == "panel-fixture"
                data = request.post_data_json
                mutations.append((url.path, data))
                if url.path == "/api/projects":
                    result = {"message": "Test", "job_id": "e" * 32}
                else:
                    assert url.path == "/api/paperclip/admin/projects" and data["project_id"] == PROJECT
                    if data["action"] == "share":
                        choice = data["choice"]
                        state.update(remote=choice["remote"], company=choice["company"], grant="authorized",
                                     revision="b" * 64 if choice["revision"] == "a"*64 else "c" * 64,
                                     cap={"profile": choice["profile"], "services": choice["services"], "draining": False})
                    elif data["action"] == "unlink":
                        assert data["revision"] == "d" * 64 and state["cap"]["profile"] == "none"
                        state.update(remote=None, company=None)
                    else:
                        assert data["action"] == "revoke" and data["revision"] == "c" * 64
                        state.update(grant="inactive", revision="d" * 64,
                                     cap={"profile": "none", "services": [], "draining": False})
                    result = {"state": "confirmed", "action": data["action"], "project_id": PROJECT, "drain": "confirmed"}
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", respond)
        base = origin.rstrip("/") + "/#/"
        page.goto(base + "new")
        switch = page.get_by_role("switch", name="Udostępnij w Paperclip")
        expect(switch).not_to_be_checked()
        page.get_by_label("Nazwa projektu", exact=True).fill("Nowy")
        database = page.get_by_label("Baza danych", exact=True)
        expect(database.locator('option')).to_have_text(["Bez bazy", "MariaDB"])
        expect(database).to_have_value("none")
        expect(database.locator('option[value="mariadb"]')).to_be_disabled()
        expect(page.get_by_text("MariaDB wymaga Laravel z włączonym HTTPS i izolacją PHP.")).to_be_visible()
        state["companies"] = []
        refresh = page.get_by_role("button", name="Odśwież Paperclip")
        refresh.tap()
        create_org = page.get_by_role("link", name="Utwórz organizację w Paperclip")
        expect(create_org).to_have_attribute("href", "https://paperclip.local/onboarding")
        expect(switch).to_be_disabled()
        state["companies"] = companies
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(create_org).to_have_count(0)
        expect(page.get_by_label("Nazwa projektu", exact=True)).to_have_value("Nowy")
        assert not mutations
        page.get_by_label("Framework", exact=True).select_option("laravel")
        expect(database.locator('option')).to_have_text(["SQLite", "MariaDB"])
        expect(database.locator('option[value="mariadb"]')).to_be_enabled()
        database.select_option("mariadb")
        https = page.get_by_role("switch", name="Włącz Auto SSL", exact=True)
        https.tap()
        expect(database.locator('option[value="mariadb"]')).to_be_disabled()
        expect(database).to_have_value("mariadb")
        expect(page.locator("#new-project-form").get_by_role("button", name="Utwórz projekt", exact=True)).to_be_disabled()
        https.tap()
        expect(database.locator('option[value="mariadb"]')).to_be_enabled()
        database.select_option("sqlite")
        switch.tap()
        organization = page.get_by_role("combobox", name="Organizacja")
        organization.select_option(RUNS[0])
        expect(page.get_by_role("combobox", name="Projekt Paperclip", exact=True)).to_have_value("create")
        expect(page.get_by_text("Firma 0 · Nowy")).to_be_visible()
        page.get_by_label("Maksymalny dostęp").select_option("developer")
        expect(page.get_by_label("MariaDB projektu", exact=False)).to_be_disabled()
        database.select_option("mariadb")
        page.get_by_label("Lokalna poczta testowa", exact=True).check()
        page.get_by_label("MariaDB projektu", exact=False).check()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#new-project-form").get_by_role("button", name="Utwórz projekt", exact=True).tap()
        page.wait_for_timeout(250)
        assert mutations[0][0] == "/api/projects"
        assert mutations[0][1]["database"] == "mariadb" and "database_transport" not in mutations[0][1]
        assert mutations[0][1]["local_mail"] is True
        assert mutations[0][1]["paperclip"] == {"company": RUNS[0], "company_revision": "0"*64, "revision": "a"*64,
            "remote": None, "remote_revision": None, "profile": "developer", "services": ["mariadb"]}

        page.goto(base + "project/demo")
        tools = page.get_by_role("region", name="DevStack Tools")
        mail = tools.get_by_role("button", name=re.compile("^Poczta testowa"))
        browser_tool = tools.get_by_role("button", name=re.compile("^Testy przeglądarkowe"))
        share = tools.get_by_role("button", name=re.compile("^Paperclip"))
        for badge in (mail, browser_tool, share):
            expect(badge).to_have_attribute("aria-expanded", "false")
        mail.tap()
        expect(tools.get_by_text("Mailpit · Działa")).to_be_visible()
        expect(tools.get_by_text("Lokalna poczta · Nie skonfigurowano dla projektu")).to_be_visible()
        browser_tool.tap()
        expect(mail).to_have_attribute("aria-expanded", "false")
        expect(tools.get_by_text("Chromium · Dostępny")).to_be_visible()
        browser_tool.tap()
        expect(browser_tool).to_have_attribute("aria-expanded", "false")
        share.tap()
        organization.select_option(RUNS[0])
        page.get_by_role("combobox", name="Projekt Paperclip", exact=True).select_option("link")
        target = page.get_by_label("Istniejący projekt Paperclip", exact=True)
        expect(target).to_contain_text("Brak projektów")
        organization.select_option(RUNS[1])
        page.get_by_role("combobox", name="Projekt Paperclip", exact=True).select_option("link")
        expect(target).to_have_value("")
        target.select_option(RUNS[2])
        page.get_by_label("Maksymalny dostęp").select_option("developer")
        page.get_by_label("Testy przeglądarkowe · Chromium", exact=False).check()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert len(mutations) == 1
        page.get_by_role("button", name="Zapisz i udostępnij").press("Enter")
        expect(tools.get_by_role("link", name="Otwórz projekt w Paperclip")).to_have_attribute(
            "href", "https://paperclip.local/OR1/projects/" + RUNS[2])
        assert mutations[1][1]["choice"] == {"company": RUNS[1], "company_revision": "1"*64, "revision": "a"*64,
            "remote": RUNS[2], "remote_revision": "4"*64, "profile": "developer", "services": ["browser"]}

        # A restart affects the permit independently of the project revision.
        def visibility(hidden):
            page.evaluate("""hidden => {
                Object.defineProperty(document, 'hidden', { value: hidden, configurable: true })
                document.dispatchEvent(new Event('visibilitychange'))
            }""", hidden)

        authorized = tools.get_by_text("Odczyt i zapis · Aktywny przydział", exact=True)
        inactive = tools.get_by_text("Odczyt i zapis · Brak przydziału", exact=True)
        expect(authorized).to_be_visible()
        tools.get_by_role("button", name="Ustaw dostęp i usługi").tap()
        page.get_by_label("Maksymalny dostęp").select_option("read-only")
        count = len(project_reads)
        state["grant"] = "inactive"
        visibility(True)
        page.clock.fast_forward(21000)
        visibility(False)
        expect(tools.get_by_text("Odczyt i zapis · Przydział niepotwierdzony")).to_be_visible()
        expect(page.get_by_label("Maksymalny dostęp")).to_have_value("read-only")
        assert len(project_reads) == count
        tools.get_by_role("button", name="Anuluj", exact=True).tap()
        expect(inactive).to_be_visible()
        expect(share).to_have_accessible_name("Paperclip · Nieaktywne")
        state["grant"] = "authorized"
        page.clock.fast_forward(21000)
        expect(authorized).to_be_visible()
        expect(share).to_have_accessible_name("Paperclip · Dostępne")
        visibility(True)
        count = len(project_reads)
        state["grant"] = "inactive"
        page.clock.fast_forward(21000)
        assert len(project_reads) == count
        visibility(False)
        expect(inactive).to_be_visible()
        assert len(project_reads) == count + 1 and len(mutations) == 2

        tools.get_by_role("button", name="Zmień powiązanie").tap()
        expect(page.get_by_label("Maksymalny dostęp")).to_have_value("read-only")
        expect(organization).to_have_value("")
        # A deleted remote can be replaced in the same organization without
        # unlinking first or inheriting the old project's write access.
        row = {"id": "40000000-0000-4000-8000-000000000004", "name": "Inny", "revision": "5" * 64}
        page.reload()
        share.tap()
        expect(tools.get_by_text("Projekt lub organizacja są niedostępne")).to_be_visible()
        tools.get_by_role("button", name="Zmień powiązanie").tap()
        with page.expect_request(lambda r: "company=" + RUNS[1] in r.url and "slug=demo" in r.url):
            organization.select_option(RUNS[1])
        page.get_by_role("combobox", name="Projekt Paperclip", exact=True).select_option("link")
        target.select_option(row["id"])
        expect(page.get_by_label("Maksymalny dostęp")).to_have_value("read-only")
        expect(page.get_by_label("Testy przeglądarkowe · Chromium", exact=False)).not_to_be_checked()
        assert len(mutations) == 2
        page.get_by_role("button", name="Zapisz i udostępnij").press("Enter")
        expect(tools.get_by_role("link", name="Otwórz projekt w Paperclip")).to_have_attribute(
            "href", "https://paperclip.local/OR1/projects/" + row["id"])
        assert mutations[2][1]["choice"] == {"company": RUNS[1], "company_revision": "1"*64, "revision": "b"*64,
            "remote": row["id"], "remote_revision": "5"*64, "profile": "read-only", "services": []}
        installed = False
        state["state"] = "offline"
        page.reload()
        expect(tools).to_have_count(0)
        page.get_by_role("button", name="Cofnij dostęp").tap()
        page.get_by_role("button", name="Potwierdź", exact=True).tap()
        expect(page.get_by_text("Bez dostępu · Brak przydziału")).to_be_visible()
        page.get_by_role("button", name="Usuń powiązanie").tap()
        page.get_by_role("button", name="Potwierdź", exact=True).tap()
        expect(page.get_by_role("button", name="Cofnij dostęp")).to_have_count(0)
        page.goto(base + "extensions/qwen")
        expect(page.get_by_text("W trakcie pracy")).to_be_visible()
        expect(page.get_by_text("Zatrzymaj Qwen", exact=True)).to_have_count(0)
        assert len(mutations) == 5 and not errors, (mutations, errors)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate("document.documentElement.classList.contains('dark')") == (theme == "dark")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Origin serving the implemented Paperclip panel")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        for width, theme in ((320, "dark"), (390, "light")):
            check_organizations(browser, args.origin, width, theme)
            print(f"PASS Native organizations, exact confirmation, conflict and local withdrawal at {width}px ({theme})")
            check_agent_setup(browser, args.origin, width, theme)
            print(f"PASS agent setup, fixed subscription, lost reply and status-only checks at {width}px ({theme})")
            check_projects(browser, args.origin, width, theme)
            print(f"PASS project sharing, Tools, emergency revoke and Qwen at {width}px ({theme})")
        for width in (320, 360):
            check_panel(browser, args.origin, width)
            print(f"PASS Paperclip panel contract at {width}px, including replacement and exact Stop")
        check_settings(browser, args.origin)
        print("PASS Access settings keyboard and touch, exact local link and no administrative mutations")
        check_owner_recovery(browser, args.origin)
        print("PASS Access settings owner form, non-echoing exact receipt and clearing")
        check_history_retry(browser, args.origin)
        print("PASS one history retry on 503, cancellation on tab change and no Stop retry")
        check_parallel_stop(browser, args.origin)
        print("PASS independent Stop while another native receipt is pending")
        check_stalled_refresh(browser, args.origin)
        print("PASS stalled refresh expires the open Stop dialog, aborts the hung read and recovers without a mutation")


if __name__ == "__main__":
    main()
