"""Exercise the DevStack AI status and controls with synthetic API replies.

Start npm run dev from frontend, then run this script with Python Playwright
and an installed Chromium.
"""

import argparse
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


LOCAL_AGENT = "local-llama-cpp"
OTHER_AGENT = "agent-fixture"


def receipt(project, session, state="authorized", agent=LOCAL_AGENT):
    return {"project_id": project, "agent_id": agent, "session_id": session,
            "state": state, "profile": "read-only", "services": []}


def check_controls(browser, origin, viewport):
    mobile = viewport["width"] < 768
    with browser.new_context(viewport=viewport, is_mobile=mobile, has_touch=mobile, service_workers="block") as context:
        page = context.new_page()
        ai_requests, withdrawals, errors = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        projects = [{"id": slug, "name": name, "eligible": True,
                     "developer_available": True, "available_services": []}
                    for slug, name in [("alpha", "Projekt A"), ("beta", "Projekt B " + "długanazwa" * 12)]]
        model = "fixture-model-" + "longname" * 12
        snapshot = {
            "admin": True, "projects": projects,
            "agents": [{"id": LOCAL_AGENT, "name": "Lokalny llama.cpp"},
                       {"id": OTHER_AGENT, "name": "Agent fixture"}],
            "availability": {"state": "ready", "models": [model]},
            "sessions": [receipt("alpha", "first-a"), receipt("beta", "first-b"),
                         receipt("beta", "other-b", agent=OTHER_AGENT)],
            # A stale backend field must never trigger polling for a response.
            "agent": LOCAL_AGENT, "last_response": {"beta": "previous-b"},
        }
        state_error = False
        replies = {
            "/api/session": {"authenticated": True, "csrf": "fixture", "password_required": True},
            "/api/state": {"services": {}, "projects": [], "preferences": {"theme": "light"}},
            "/api/extensions": [{"id": "local-ai", "menu": {"label": "AI", "icon": "wrench", "order": 1}}],
            "/api/notifications/poll": {"items": [], "unread": 0, "categories": []},
            "/api/ai/state": snapshot,
        }

        def reply(route):
            path = urlparse(route.request.url).path
            if path.startswith("/api/ai/"):
                ai_requests.append((route.request.method, path))
            if path == "/api/ai/state" and state_error:
                route.fulfill(status=503, json={"ok": False})
                return
            if path in ("/api/ai/stop", "/api/ai/profile"):
                body = route.request.post_data_json
                withdrawals.append((path, body))
                session = body.get("session", body.get("previous"))
                row = next(r for r in snapshot["sessions"] if r["session_id"] == session)
                row["state"] = "finished"
                result = {"state": "finished" if path.endswith("/stop") else "revoked", "session_id": session}
            else:
                result = replies.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", reply)
        page.goto(origin)
        if mobile:
            page.get_by_role("button", name="Otwórz menu").click()
        page.get_by_role("navigation", name="Rozszerzenia").get_by_role("button", name="AI", exact=True).click()
        assert urlparse(page.url).fragment == "/extensions/local-ai"

        def chat_absent():
            expect(page.get_by_role("heading", name="Zadanie dla modelu")).to_have_count(0)
            expect(page.get_by_label("Model", exact=True)).to_have_count(0)
            expect(page.get_by_role("textbox", name="Polecenie")).to_have_count(0)
            for name in ["Wyślij do modelu", "Anuluj odpowiedź"]:
                expect(page.get_by_role("button", name=name)).to_have_count(0)

        project = page.get_by_label("Projekt", exact=True)
        agent = page.get_by_label("Agent", exact=True)
        confirmed = page.get_by_role("status").filter(has_text="Potwierdzony profil")
        expect(project).to_have_value("alpha")
        expect(page.get_by_text(model, exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.get_by_role("radio", name="Tylko odczyt", exact=True)).to_have_accessible_description(
            "Agent może odczytywać pliki projektu.")
        chat_absent()
        state_error = True
        expect(page.get_by_text("Nie udało się potwierdzić stanu w DevStack.").first).to_be_visible()
        expect(page.get_by_role("button", name="Zatrzymaj sesję")).to_have_count(0)
        state_error = False
        expect(project).to_have_value("alpha")
        expect(confirmed).to_contain_text("Tylko odczyt")

        project.select_option("beta")
        agent.select_option(OTHER_AGENT)
        expect(confirmed).to_contain_text("Tylko odczyt")
        agent.select_option(LOCAL_AGENT)
        original = page.get_by_role("listitem").filter(has_text="first-b")
        original_stop = original.get_by_role("button", name="Zatrzymaj sesję")
        original_stop.focus()
        page.keyboard.press("Enter")
        dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?")
        expect(dialog.get_by_text("first-b", exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="Anuluj", exact=True)).to_be_focused()
        assert dialog.evaluate("dialog => dialog.scrollWidth <= dialog.clientWidth")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(original_stop).to_be_focused()

        original_stop.click()
        expect(dialog.get_by_text("first-b", exact=True)).to_be_visible()
        snapshot["sessions"][1] = receipt("beta", "next-b", "recovery_required")
        expect(dialog).to_have_count(0)
        assert not withdrawals
        row = page.get_by_role("listitem").filter(has_text="next-b")
        expect(row.get_by_text("Wymaga odzyskania")).to_be_visible()
        chat_absent()
        row.get_by_role("button", name="Zatrzymaj sesję").click()
        expect(dialog.get_by_text("next-b", exact=True)).to_be_visible()
        dialog.get_by_role("button", name="Potwierdź zatrzymanie").click()
        expect(row.get_by_text("Zakończona")).to_be_visible()
        expect(confirmed).to_contain_text("Brak dostępu")
        expect(page.get_by_text("other-b", exact=True)).to_be_visible()

        snapshot["sessions"].append(receipt("beta", "revoke-b"))
        expect(confirmed).to_contain_text("Tylko odczyt")
        page.get_by_role("radio", name="Brak dostępu", exact=True).check()
        page.get_by_role("button", name="Zleć zmianę profilu").click()
        expect(confirmed).to_contain_text("Brak dostępu")
        chat_absent()
        assert withdrawals[0] == ("/api/ai/stop", {"project": "beta", "agent": LOCAL_AGENT, "session": "next-b"})
        path, revoke = withdrawals[1]
        assert (path, revoke["project"], revoke["agent"], revoke["profile"], revoke["previous"]) == (
            "/api/ai/profile", "beta", LOCAL_AGENT, "none", "revoke-b",
        )
        assert set(ai_requests) == {("GET", "/api/ai/state"), ("POST", "/api/ai/stop"), ("POST", "/api/ai/profile")}
        assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:5173")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        for width, height in [(1366, 900), (320, 640), (360, 800)]:
            check_controls(browser, args.origin, {"width": width, "height": height})
            print(f"PASS AI route {width}x{height}: status, recovery stop, revoke, and no chat controls or requests")


if __name__ == "__main__":
    main()
