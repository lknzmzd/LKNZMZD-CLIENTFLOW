"""Optional actual-browser smoke test; requires Playwright and local Chromium.

Run from repository root: python tests/browser_smoke.py
Set CHROMIUM_PATH to use a custom Chromium executable.
"""
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from datetime import date

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from app import LocalServer
from workspaces import WorkspaceStore

PASSWORD="fictional-browser-password"

def main():
    with tempfile.TemporaryDirectory() as d:
        store=WorkspaceStore(Path(d)/"browser.sqlite3")
        store.create_workspace("Studio Demo","owner",PASSWORD)
        store.create_workspace("Other Workspace","other",PASSWORD)
        token=store.login("owner",PASSWORD)
        store.add_member(token,"reader",PASSWORD,"viewer")
        other=store.login("other",PASSWORD)
        store.add_client(other,"Invisible other client")
        server=LocalServer(("127.0.0.1",0),store)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                exe=os.environ.get("CHROMIUM_PATH") or shutil.which("chromium") or shutil.which("chromium-browser")
                browser=p.chromium.launch(executable_path=exe,headless=True)
                page=browser.new_page(viewport={"width":1440,"height":960})
                errors=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.goto(server.origin)
                page.get_by_label("Username").fill("owner")
                page.get_by_label("Password",exact=True).fill(PASSWORD)
                page.get_by_role("button",name="Sign in").click()
                expect(page.get_by_role("heading",name="Studio Demo")).to_be_visible()
                expect(page.get_by_text("Invisible other client")).to_have_count(0)
                page.get_by_text("Add client",exact=True).click()
                form=page.locator('form[action="/clients"]')
                form.get_by_label("Client name").fill("North Design")
                form.get_by_label("Company").fill("North Studio")
                form.get_by_label("Email").fill("demo@example.test")
                form.get_by_role("button",name="Create client").click()
                profile=page.locator(".profile").filter(has_text="North Design")
                expect(profile).to_be_visible()
                profile.get_by_text("Edit profile",exact=True).click()
                profile.get_by_label("Phone").fill("555-0100")
                profile.get_by_role("button",name="Save client").click()
                expect(profile.get_by_text("555-0100")).to_be_visible()
                profile.locator("summary").filter(has_text="Log interaction").click()
                interaction=profile.locator('form[action="/interactions"]')
                interaction.get_by_label("Channel").select_option("Meeting")
                interaction.get_by_label("Summary").fill("Discussed layout")
                interaction.get_by_role("button",name="Log interaction").click()
                profile.get_by_text("Projects & interaction history").click()
                expect(profile.get_by_text("Discussed layout")).to_be_visible()
                page.get_by_text("Add project",exact=True).click()
                project_form=page.locator('form[action="/jobs"]')
                project_form.get_by_label("Project title").fill("Kitchen design")
                project_form.get_by_label("Estimated amount (EUR)").fill("1450.25")
                project_form.get_by_label("Deadline").fill(date.today().isoformat())
                project_form.get_by_label("Priority").select_option("High")
                project_form.get_by_label("Project notes").fill("Finish concept")
                project_form.get_by_role("button",name="Create project").click()
                project=page.locator(".project").filter(has_text="Kitchen design")
                expect(project).to_be_visible()
                project.get_by_label("Move to").select_option("In progress")
                project.get_by_role("button",name="Save status").click()
                expect(page.locator(".lane").filter(has=page.get_by_role("heading",name="In progress",exact=True)).locator(".project")).to_have_count(1)
                project.get_by_text("Project details",exact=True).click()
                project.get_by_text("Add task or milestone").click()
                task=project.locator('form[action="/tasks"]')
                task.get_by_label("Task / milestone").fill("Client approval")
                task.get_by_label("Type").select_option("Milestone")
                task.get_by_role("button",name="Add task").click()
                project.get_by_text("Project details",exact=True).click()
                expect(project.get_by_text("Client approval")).to_be_visible()
                project.get_by_role("button",name="Complete",exact=True).click()
                expect(project.get_by_text("1 of 1 tasks complete")).to_be_visible()
                page.locator(".filters").get_by_label("Search clients or projects").fill("North Studio")
                page.locator(".filters").get_by_label("Priority").select_option("High")
                page.get_by_role("button",name="Apply").click()
                expect(project).to_be_visible()
                page.locator(".filters").get_by_label("Search clients or projects").fill("no matches")
                page.get_by_role("button",name="Apply").click()
                expect(page.locator(".project")).to_have_count(0)
                page.get_by_role("link",name="Clear",exact=True).click()
                expect(project).to_be_visible()
                page.set_viewport_size({"width":390,"height":844})
                page.wait_for_timeout(150)
                overflow=page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                assert not overflow,"Page overflows horizontally on mobile (Kanban should scroll internally)"
                assert page.locator(".kanban").evaluate("(e)=>e.scrollWidth > e.clientWidth"),"Kanban must scroll internally"
                page.set_viewport_size({"width":1440,"height":960})
                page.get_by_role("button",name="Sign out").click()
                page.get_by_label("Username").fill("reader")
                page.get_by_label("Password",exact=True).fill(PASSWORD)
                page.get_by_role("button",name="Sign in").click()
                expect(project).to_be_visible()
                expect(page.locator('form[action="/edit-client"]')).to_have_count(0)
                expect(page.locator('form[action="/tasks"]')).to_have_count(0)
                expect(page.get_by_text("Invisible other client")).to_have_count(0)
                assert not errors,errors
                browser.close()
        finally:
            server.shutdown()
            thread.join(2)
            server.server_close()
    print("Browser smoke passed: sign-in, CRM forms, Kanban, tasks, filters, viewer, workspace isolation, mobile overflow.")

if __name__=="__main__":
    main()
