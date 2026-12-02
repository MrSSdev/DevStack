"""Exercise chat drafts through the DevStack AI route with synthetic API replies.

Start npm run dev from frontend, then run this script with Python Playwright
and an installed Chromium.
"""

import argparse
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


LOCAL_AGENT = "local-llama-cpp"
OTHER_AGENT = "agent-fixture"


def receipt(project, session, state="authorized"):
    return {"project_id": project, "agent_id": LOCAL_AGENT, "session_id": session,
            "state": state, "profile": "read-only", "services": []}


def check_drafts(browser, origin):
    context = browser.new_context(service_workers="block")
    try:
        page = context.new_page()
        chats, withdrawals, errors = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        model = "fixture-model"
        alpha = {"id": "alpha", "name": "Projekt A", "eligible": True,
                 "developer_available": True, "available_services": []}
        beta = {"id": "beta", "name": "Projekt B", "eligible": True,
                "developer_available": True, "available_services": []}
        snapshot = {
            "admin": True, "agent": LOCAL_AGENT, "projects": [alpha, beta],
            "agents": [{"id": LOCAL_AGENT, "name": "Lokalny llama.cpp"},
                       {"id": OTHER_AGENT, "name": "Agent fixture"}],
            "availability": {"state": "ready", "models": [model]},
            "sessions": [receipt("alpha", "first-a"), receipt("beta", "first-b")],
        }
        state_error = False
        hold_state = False
        held_state_reads = []
        replies = {
            "/api/session": {"authenticated": True, "csrf": "fixture", "password_required": True},
            "/api/state": {"services": {}, "projects": [], "preferences": {"theme": "light"}},
            "/api/extensions": [{"id": "local-ai", "menu": {"label": "AI", "icon": "wrench", "order": 1}}],
            "/api/notifications/poll": {"items": [], "unread": 0, "categories": []},
            "/api/ai/state": snapshot,
        }

        def reply(route):
            nonlocal hold_state
            path = urlparse(route.request.url).path
            if path == "/api/ai/state" and hold_state:
                held_state_reads.append(route)
                return
            if path == "/api/ai/state" and state_error:
                route.fulfill(status=503, json={"ok": False})
                return
            if path.startswith("/api/ai/response/"):
                result = {"state": "idle", "response_id": None, "text": "", "tools": [], "error": None}
            elif path == "/api/ai/chat":
                chats.append(route.request.post_data_json)
                result = {"state": "accepted"}
            elif path in ("/api/ai/stop", "/api/ai/profile"):
                body = route.request.post_data_json
                withdrawals.append((path, body))
                session = body.get("session", body.get("previous"))
                snapshot["sessions"] = [receipt(body["project"], session, "finished")]
                hold_state = True
                result = {"state": "finished" if path.endswith("/stop") else "revoked", "session_id": session}
            else:
                result = replies.get(path, {})
            route.fulfill(json={"ok": True, "result": result})

        page.route("**/api/**", reply)
        page.goto(origin)
        page.get_by_role("navigation", name="Rozszerzenia").get_by_role("button", name="AI", exact=True).click()
        assert urlparse(page.url).fragment == "/extensions/local-ai"
        project = page.get_by_label("Projekt", exact=True)
        prompt = page.get_by_role("textbox", name="Polecenie")
        send = page.get_by_role("button", name="Wyślij do modelu")
        expect(project).to_have_value("alpha")
        prompt.fill("Keep this draft during stable polling")
        expect(send).to_be_enabled()
        with page.expect_response("**/api/ai/state"):
            pass
        expect(prompt).to_have_value("Keep this draft during stable polling")
        state_error = True
        expect(send).to_have_count(0)
        state_error = False
        expect(prompt).to_have_value("Keep this draft during stable polling")
        expect(send).to_be_enabled()

        # Switch agents and activate the former send button in the same browser turn.
        agent_select = page.get_by_label("Agent", exact=True)
        agent_select.evaluate("""(select, otherAgent) => {
          const button = [...document.querySelectorAll('button')].find(el => el.textContent === 'Wyślij do modelu')
          select.value = otherAgent
          select.dispatchEvent(new Event('change', { bubbles: true }))
          button.click()
        }""", OTHER_AGENT)
        expect(agent_select).to_have_value(OTHER_AGENT)
        expect(send).to_have_count(0)
        agent_select.select_option(LOCAL_AGENT)
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()
        assert chats == []
        prompt.fill("Discard on project switch")
        expect(send).to_be_enabled()

        # Change project and activate the former send button in the same browser turn.
        page.evaluate("""() => {
          const select = [...document.querySelectorAll('select')].find(el => el.value === 'alpha')
          const button = [...document.querySelectorAll('button')].find(el => el.textContent === 'Wyślij do modelu')
          select.value = 'beta'
          select.dispatchEvent(new Event('change', { bubbles: true }))
          button.click()
        }""")
        expect(project).to_have_value("beta")
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()
        assert chats == []
        project.select_option("alpha")
        expect(prompt).to_have_value("")
        prompt.fill("Old grant draft")
        expect(send).to_be_enabled()

        # Replace the grant under an in-progress click. The project and profile labels stay the same.
        bounds = send.bounding_box()
        page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
        page.mouse.down()
        snapshot["sessions"] = [receipt("alpha", "first-a", "finished"), receipt("alpha", "next-a"),
                                receipt("beta", "first-b")]
        expect(page.get_by_text("next-a", exact=True)).to_be_visible()
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()
        page.mouse.up()
        assert chats == []

        prompt.fill("Discard if selected project disappears")
        expect(send).to_be_enabled()
        snapshot["projects"] = [beta]
        snapshot["sessions"] = [receipt("beta", "first-b")]
        expect(project).to_have_value("beta")
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()
        assert chats == []

        prompt.fill("Discard at session end")
        expect(send).to_be_enabled()
        snapshot["sessions"] = [receipt("beta", "first-b", "finished")]
        snapshot["last_response"] = {"beta": "first-b"}
        expect(page.get_by_text("Przydziel projekt, aby rozpocząć sesję.")).to_be_visible()
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()
        prompt.fill("Made before any assignment")
        snapshot["sessions"].append(receipt("beta", "next-b"))
        expect(page.get_by_text("next-b", exact=True)).to_be_visible()
        expect(prompt).to_have_value("")
        expect(send).to_be_disabled()

        for action, session, replacement in [("stop", "next-b", "revoke-b"), ("profile", "revoke-b", "fresh-b")]:
            draft = f"Discard after successful {action}"
            prompt.fill(draft)
            expect(send).to_be_enabled()
            if action == "stop":
                row = page.get_by_role("listitem").filter(has_text=session)
                row.get_by_role("button", name="Zatrzymaj sesję").click()
                submit = page.get_by_role("alertdialog").get_by_role("button", name="Potwierdź zatrzymanie")
                pending = page.get_by_text("Oczekiwanie na potwierdzenie zatrzymania.", exact=True)
            else:
                page.get_by_role("radio", name="Brak dostępu", exact=True).check()
                submit = page.get_by_role("button", name="Zleć zmianę profilu")
                pending = page.get_by_text("Oczekiwanie na potwierdzenie profilu", exact=False)

            with page.expect_request(lambda request: hold_state and urlparse(request.url).path == "/api/ai/state"):
                with page.expect_response(f"**/api/ai/{action}") as response:
                    submit.click()
            try:
                assert response.value.ok
                expect(pending).to_have_count(0)
                expect(prompt).to_have_value(draft)
                expect(send).to_be_disabled()
                send.evaluate("button => button.click()")
                assert chats == []
                assert held_state_reads
            finally:
                hold_state = False
                for route in held_state_reads:
                    route.fulfill(json={"ok": True, "result": snapshot})
                held_state_reads.clear()
            expect(page.get_by_text("Przydziel projekt, aby rozpocząć sesję.")).to_be_visible()
            expect(prompt).to_have_value("")
            expect(send).to_be_disabled()
            snapshot["sessions"].append(receipt("beta", replacement))
            expect(page.get_by_text(replacement, exact=True)).to_be_visible()

        assert withdrawals[0] == ("/api/ai/stop", {"project": "beta", "agent": LOCAL_AGENT, "session": "next-b"})
        path, revoke = withdrawals[1]
        assert (path, revoke["project"], revoke["agent"], revoke["profile"], revoke["previous"]) == (
            "/api/ai/profile", "beta", LOCAL_AGENT, "none", "revoke-b",
        )
        prompt.fill("Only send this sibling project draft")
        with page.expect_response("**/api/ai/chat"):
            send.click()
        assert chats == [{"project": "beta", "session": "fresh-b", "model": model,
                          "prompt": "Only send this sibling project draft"}]
        assert not errors, errors
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:5173")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        check_drafts(browser, args.origin)
    print("PASS AI route: agent, project and session draft scope, withdrawals during pending refresh, and exact POST scope")


if __name__ == "__main__":
    main()
