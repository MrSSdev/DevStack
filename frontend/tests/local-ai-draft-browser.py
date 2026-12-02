"""Exercise chat drafts through the DevStack AI route with synthetic API replies.

Start npm run dev from frontend, then run this script with Python Playwright
and an installed Chromium.
"""

import argparse
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


def receipt(project, session, state="authorized"):
    return {"project_id": project, "session_id": session, "state": state, "profile": "read-only"}


def check_drafts(browser, origin):
    context = browser.new_context(service_workers="block")
    try:
        page = context.new_page()
        chats, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        model = "fixture-model"
        alpha = {"id": "alpha", "name": "Projekt A", "eligible": True}
        beta = {"id": "beta", "name": "Projekt B", "eligible": True}
        snapshot = {
            "admin": True, "agent": "local-llama-cpp", "projects": [alpha, beta],
            "availability": {"state": "ready", "models": [model]},
            "sessions": [receipt("alpha", "first-a"), receipt("beta", "first-b")],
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
            if path == "/api/ai/state" and state_error:
                route.fulfill(status=503, json={"ok": False})
                return
            if path.startswith("/api/ai/response/"):
                result = {"state": "idle", "response_id": None, "text": "", "tools": [], "error": None}
            elif path == "/api/ai/chat":
                chats.append(route.request.post_data_json)
                result = {"state": "accepted"}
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

        prompt.fill("Only send this sibling project draft")
        with page.expect_response("**/api/ai/chat"):
            send.click()
        assert chats == [{"project": "beta", "session": "next-b", "model": model,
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
    print("PASS AI route: stable draft, switch, same-project successor, fallback project, and exact POST scope")


if __name__ == "__main__":
    main()
