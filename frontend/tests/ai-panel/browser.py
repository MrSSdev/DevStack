"""Check the standalone components in Vite with Chromium and test-only props.

Start `npm run dev -- --port 3000` from frontend, then run this script using
Python with Playwright and an installed Chromium.
"""

import argparse
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


def check_layout(page):
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def check_extension_entry(browser, origin, width, height, theme, output):
    """Render the existing extension through App with test-only API replies."""
    responses = {
        "/api/session": {"authenticated": True, "csrf": "test", "password_required": False},
        "/api/state": {"services": {}, "projects": [], "preferences": {"theme": theme}},
        "/api/extensions": [{"id": "devstack-tools", "menu": {"label": "Tools", "icon": "wrench", "order": 1}}],
        "/api/extensions/devstack-tools": {
            "state": "active", "version": "0.3.1", "description": "Lokalne narzędzia i instrukcje.",
            "build": "test", "view": {"title": "DevStack Tools", "sections": [
                {"id": "overview", "label": "Przegląd", "kind": "overview"},
            ]}, "terminal": [], "tools": [],
        },
        "/api/notifications/poll": {"items": [], "unread": 0, "categories": []},
    }
    context = browser.new_context(viewport={"width": width, "height": height}, service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reply(route):
        path = urlparse(route.request.url).path
        route.fulfill(json={"ok": True, "result": responses.get(path, {})})

    page.route("**/api/**", reply)
    page.goto(origin + "/#/extensions/devstack-tools")
    expect(page.get_by_role("heading", name="DevStack Tools", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Aktywne wydanie 0.3.1")).to_be_visible()
    expect(page.get_by_role("heading", name="Panel AI")).to_have_count(0)
    check_layout(page)
    assert not errors, errors
    page.screenshot(path=output / f"existing-extension-{width}-{theme}.png")
    context.close()


def check_panel(browser, origin, width, height, theme, output):
    context = browser.new_context(viewport={"width": width, "height": height}, service_workers="block")
    page = context.new_page()
    errors, network = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: network.append(request.url))
    page.goto(origin + "/tests/ai-panel/?theme=" + theme)
    expect(page.get_by_role("heading", name="Panel AI", level=1)).to_be_visible()
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == theme
    providers = page.get_by_role("region", name="Dostawcy i modele")
    expect(providers.get_by_text("Poza siecią")).to_be_visible()
    expect(providers.get_by_text("Stan nieznany")).to_be_visible()
    check_layout(page)
    access = page.get_by_role("region", name="Dostęp do projektu")
    sessions = page.get_by_role("region", name="Sesje wykonawcze")
    access_box, session_box = access.bounding_box(), sessions.bounding_box()
    if width < 1280:
        assert session_box["y"] >= access_box["y"] + access_box["height"]
    else:
        assert session_box["x"] >= access_box["x"] + access_box["width"]
    page.screenshot(path=output / f"ai-panel-{width}-{theme}.png", full_page=True)

    project = access.get_by_role("combobox", name="Projekt")
    current_profile = access.get_by_role("status").filter(has_text="Potwierdzony profil")
    apply_profile = access.get_by_role("button", name="Zleć zmianę profilu")
    expect(current_profile).to_have_text("Potwierdzony profilTylko odczyt")
    expect(apply_profile).to_be_disabled()
    project.focus()
    page.keyboard.press("Tab")
    expect(access.get_by_role("radio", name="Tylko odczyt")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(access.get_by_role("radio", name="Deweloper")).to_be_checked()
    assert page.evaluate("aiPanelFixture.profileRequests") == []
    page.evaluate("aiPanelFixture.replaceGrant()")
    expect(apply_profile).to_be_disabled()
    expect(access.get_by_role("radio", name="Tylko odczyt")).to_be_checked()
    access.get_by_role("radio", name="Deweloper").check()
    page.keyboard.press("Tab")
    expect(apply_profile).to_be_focused()
    page.keyboard.press("Enter")
    assert page.evaluate("aiPanelFixture.profileRequests") == [
        {"projectId": "alpha", "agentId": "agent-a", "profile": "developer",
         "previousSessionId": "second-assignment", "services": []},
    ]
    expect(apply_profile).to_be_disabled()
    expect(access.get_by_role("radio", name="Deweloper")).to_be_disabled()
    expect(current_profile).to_have_text("Potwierdzony profilTylko odczyt")
    expect(access.get_by_text("Oczekiwanie na potwierdzenie profilu „Deweloper”.")).to_be_visible()
    project.select_option("beta")
    expect(current_profile).to_have_text("Potwierdzony profilBrak dostępu")
    expect(access.get_by_text("Oczekiwanie na potwierdzenie", exact=False)).to_have_count(0)
    expect(apply_profile).to_be_disabled()
    project.select_option("gamma")
    expect(access.get_by_text("Stan nieznany")).to_be_visible()
    expect(apply_profile).to_have_count(0)
    project.select_option("alpha")
    page.evaluate("aiPanelFixture.settleProfile('error')")
    expect(access.get_by_role("alert")).to_contain_text("Nie udało się potwierdzić")
    expect(current_profile).to_have_text("Potwierdzony profilTylko odczyt")
    access.get_by_role("radio", name="Deweloper").check()
    apply_profile.click()
    page.evaluate("aiPanelFixture.settleProfile('confirm')")
    expect(current_profile).to_have_text("Potwierdzony profilDeweloper")
    expect(apply_profile).to_be_disabled()

    running = sessions.get_by_role("listitem").filter(has_text="session-alpha")
    sibling = sessions.get_by_role("listitem").filter(has_text="session-beta")
    stop = running.get_by_role("button", name="Zatrzymaj sesję")
    terminal = sessions.get_by_role("listitem").filter(has_text="session-delta")
    expect(terminal.get_by_role("button")).to_have_count(0)
    stop.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?")
    cancel = dialog.get_by_role("button", name="Anuluj")
    confirm = dialog.get_by_role("button", name="Potwierdź zatrzymanie")
    expect(cancel).to_be_focused()
    expect(dialog.get_by_text("session-alpha")).to_be_visible()
    check_layout(page)
    page.screenshot(path=output / f"ai-panel-stop-{width}-{theme}.png")
    for key, focused in (("Tab", confirm), ("Tab", cancel), ("Shift+Tab", confirm), ("Shift+Tab", cancel)):
        page.keyboard.press(key)
        expect(focused).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(stop).to_be_focused()
    assert page.evaluate("aiPanelFixture.stopRequests") == []
    stop.click()
    cancel.click()
    expect(dialog).to_have_count(0)
    expect(stop).to_be_focused()
    assert page.evaluate("aiPanelFixture.stopRequests") == []
    stop.click()
    confirm.click()
    assert page.evaluate("aiPanelFixture.stopRequests") == ["session-alpha"]
    expect(running.get_by_role("heading", name="Agent A")).to_be_focused()
    expect(running.get_by_text("Działa", exact=True)).to_be_visible()
    expect(running.get_by_text("Oczekiwanie na potwierdzenie zatrzymania.")).to_be_visible()
    expect(stop).to_have_count(0)
    expect(sibling.get_by_role("button", name="Zatrzymaj sesję")).to_be_enabled()
    page.evaluate("aiPanelFixture.settleStop('error')")
    expect(running.get_by_role("alert")).to_have_text("Nie udało się potwierdzić zatrzymania sesji.")
    stop.click()
    confirm.click()
    page.evaluate("aiPanelFixture.settleStop('confirm')")
    expect(running.get_by_text("Zakończona", exact=True)).to_be_visible()
    expect(sibling.get_by_text("Działa", exact=True)).to_be_visible()
    assert page.evaluate("aiPanelFixture.stopRequests") == ["session-alpha", "session-alpha"]
    assert not errors, errors
    assert all(url.startswith(origin + "/") and not urlparse(url).path.startswith("/api/") for url in network), network
    context.close()
    print(f"PASS {width}×{height} {theme}: layout, keyboard, project profiles and scoped stop")


def check_stop_refresh(browser, origin, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height}, service_workers="block")
    page = context.new_page()
    for outcome in ("finished", "removed"):
        page.goto(origin + "/tests/ai-panel/?theme=" + theme)
        sessions = page.get_by_role("region", name="Sesje wykonawcze")
        row = sessions.get_by_role("listitem").filter(has_text="session-alpha")
        row.get_by_role("button", name="Zatrzymaj sesję").click()
        dialog = page.get_by_role("alertdialog", name="Zatrzymać tę sesję?")
        expect(dialog.get_by_text("session-alpha")).to_be_visible()
        page.keyboard.press("Tab")
        expect(dialog.get_by_role("button", name="Potwierdź zatrzymanie")).to_be_focused()
        page.evaluate("outcome => aiPanelFixture.refreshSession('session-alpha', outcome)", outcome)
        expect(dialog).to_have_count(0)
        if outcome == "finished":
            expect(row.get_by_text("Zakończona", exact=True)).to_be_visible()
            expect(row.get_by_role("heading", name="Agent A")).to_be_focused()
        else:
            expect(row).to_have_count(0)
            expect(sessions.get_by_role("heading", name="Sesje wykonawcze")).to_be_focused()
        page.keyboard.press("Enter")
        assert page.evaluate("aiPanelFixture.stopRequests") == []
    context.close()
    print(f"PASS {width}×{height} {theme}: external finish and removal restore focus without a stop")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:3000")
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright, playwright.chromium.launch(executable_path=args.chromium) as browser:
        for width, height in [(360, 800), (1366, 900)]:
            for theme in ("light", "dark"):
                check_extension_entry(browser, args.origin, width, height, theme, args.output)
                check_panel(browser, args.origin, width, height, theme, args.output)
                check_stop_refresh(browser, args.origin, width, height, theme)


if __name__ == "__main__":
    main()
