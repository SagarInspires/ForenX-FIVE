"""Browser integration scenarios. Run with python -m tests.browser_e2e."""
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urljoin

import cv2 as cv
import numpy as np
from playwright.sync_api import expect, sync_playwright

from app import Handler
from forensic.accounts import Accounts
from forensic.store import Store, png
from tests.test_forenx import fixture


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def run(page, url):
    results = []
    page.on("pageerror", lambda error: results.append(str(error)))
    page.goto(url)
    expect(page).to_have_title("ForenX FIVE")
    expect(page.get_by_role("heading", name="Cases", exact=True)).to_be_visible()
    expect(page.locator("#workspace")).to_be_hidden()
    expect(page.locator("#upload")).to_be_hidden()
    page.get_by_role("button", name="New case").click()
    page.get_by_label("Case name").fill("Roadside CCTV review")
    page.get_by_label("Investigator").fill("Examiner")
    page.get_by_role("button", name="Create case").click()
    open_case = page.get_by_role("link", name="Open case: Roadside CCTV review")
    expect(open_case).to_be_visible()
    expect(page.locator("#workspace")).to_be_hidden()
    page.get_by_label("Search cases").fill("missing")
    expect(open_case).to_be_hidden()
    page.get_by_label("Search cases").fill("Roadside")
    open_case.click()
    expect(page.locator("#workspaceCase")).to_have_text("Roadside CCTV review")
    expect(page.locator("#dashboard")).to_be_hidden()
    expect(page.locator("#workspace")).to_be_visible()

    original = png(fixture())
    page.locator("#upload").set_input_files({"name": "plate.png", "mimeType": "image/png", "buffer": original})
    expect(page.locator("#afterName")).to_have_text("Source view")
    expect(page.locator("#evidence code")).to_have_text(checksum(original))
    with page.expect_download() as downloaded_source:
        page.get_by_role("link", name="Original file").click()
    assert downloaded_source.value.path().read_bytes() == original

    tabs = page.get_by_role("navigation", name="Tool panels")
    tabs.get_by_role("button", name="Spatial filters").click()
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(page.locator("#record h2")).to_have_text("Preview")
    expect(page.locator(".operation-preview")).to_be_visible()
    expect(page.locator("#history button")).to_have_count(1)

    def operation(button):
        with page.expect_response(lambda response: response.request.method == "POST" and
                                  response.url.endswith("/operations")) as result:
            button.click()
        assert result.value.status == 201, result.value.text()
        return result.value.json()

    gaussian = page.get_by_role("button", name="Apply gaussian blur", exact=True)
    expect(page.locator("#cascade")).not_to_be_checked()
    first = operation(gaussian)
    second = operation(gaussian)
    assert first["parent"] == second["parent"]
    assert first["meta"]["sha256"] == second["meta"]["sha256"]
    expect(gaussian).to_be_enabled()
    page.locator("#cascade").check()
    chained = operation(gaussian)
    assert chained["parent"] == second["id"]
    assert chained["meta"]["sha256"] != second["meta"]["sha256"]
    expect(gaussian).to_be_enabled()
    page.locator("#cascade").uncheck()

    tabs.get_by_role("button", name="Geometry").click()
    page.get_by_role("button", name="Crop to ROI", exact=True).click()
    before = page.locator("#beforeCrop")
    expect(before).to_be_visible()
    expect(page.locator("#afterPane")).to_be_hidden()
    bounds = before.bounding_box()
    page.mouse.move(bounds["x"] + 15, bounds["y"] + 13)
    page.mouse.down()
    page.mouse.move(bounds["x"] + 98, bounds["y"] + 69, steps=5)
    page.mouse.up()
    crop = operation(page.get_by_role("button", name="Apply crop to roi", exact=True))
    expect(page.locator("#afterName")).to_have_text("Crop to ROI")
    expect(page.locator("#canvas")).to_have_attribute("width", str(crop["meta"]["roi"][2]))
    expect(page.locator("#beforePane")).to_be_hidden()
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.locator("#beforePane")).to_be_visible()
    expect(page.locator("#afterPane")).to_be_visible()

    with page.expect_download() as derivative:
        page.get_by_role("link", name="Export PNG").click()
    assert checksum(derivative.value.path().read_bytes()) == crop["meta"]["sha256"]
    page.get_by_role("button", name="Verify audit").click()
    expect(page.locator("#record")).to_contain_text("6 entries verified.")
    with page.expect_download() as exported_audit:
        page.get_by_role("link", name="Audit JSON").click()
    audit = json.loads(exported_audit.value.path().read_bytes())
    assert audit["sha256"] == checksum(original)
    assert audit["ledger"][-1]["digest"]
    report_link = page.get_by_role("link", name="Case report").get_attribute("href")
    report = page.request.get(urljoin(url, report_link))
    assert report.ok and "Evidence processing report" in report.text()
    page.get_by_role("link", name="Back to Cases").click()
    expect(page.locator("#dashboard")).to_be_visible()
    expect(page.locator("#workspace")).to_be_hidden()
    page.go_back()
    expect(page.locator("#workspace")).to_be_visible()
    expect(page.locator("#afterName")).to_have_text("Crop to ROI")
    page.reload()
    expect(page.locator("#workspaceCase")).to_have_text("Roadside CCTV review")
    expect(page.locator("#caseList")).to_be_hidden()
    expect(page.locator("#controls")).to_be_enabled()
    assert not results, results

    # Compact windows keep the document fixed while the settings pane can scroll.
    page.set_viewport_size({"width": 1100, "height": 600})
    expect(page.locator("#settingsActions")).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollHeight <= window.innerHeight + 1")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert page.evaluate("document.documentElement.scrollHeight <= window.innerHeight + 1")
    panes = page.get_by_role("navigation", name="Workspace panels")
    panes.get_by_role("button", name="Tools").click()
    expect(page.locator("#viewerPanel")).to_be_hidden()
    page.get_by_label("Tool category").select_option(label="Spatial filters")
    expect(page.get_by_role("button", name="Apply gaussian blur", exact=True)).to_be_in_viewport()
    panes.get_by_role("button", name="Evidence").click()
    expect(page.locator("#evidencePanel")).to_be_visible()
    expect(page.locator("#toolPanel")).to_be_hidden()
    panes.get_by_role("button", name="Viewer").click()
    expect(page.locator("#viewerPanel")).to_be_visible()
    page.set_viewport_size({"width": 1500, "height": 1000})


def video_run(page, folder):
    path = folder / "traffic.avi"
    image = fixture()
    h, w = image.shape[:2]
    writer = cv.VideoWriter(str(path), cv.VideoWriter_fourcc(*"MJPG"), 15, (w, h))
    assert writer.isOpened(), "MJPEG test encoder is unavailable."
    for i in range(12):
        dx, dy = ((0, 0), (3, -2), (-2, 2))[i % 3]
        frame = cv.warpAffine(image, np.float32([[1, 0, dx], [0, 1, dy]]), (w, h))
        writer.write(frame)
    writer.release()
    page.locator("#upload").set_input_files(path)
    expect(page.locator("#viewNote")).to_contain_text("traffic.avi")
    tabs = page.get_by_role("navigation", name="Tool panels")
    tabs.get_by_role("button", name="Video frames", exact=True).click()
    page.get_by_label("Frame indices").fill("0,1,2")
    page.get_by_role("button", name="Align & fuse", exact=True).click()
    expect(page.locator("#afterName")).to_have_text("Aligned frame fusion")
    tabs.get_by_role("button", name="Stabilization", exact=True).click()
    page.locator("#stabilizeEnd").fill("11")
    page.get_by_role("button", name="Apply stabilization", exact=True).click()
    expect(page.locator("#afterName")).to_have_text("Stabilized video", timeout=15000)
    with page.expect_download() as result:
        page.get_by_role("link", name="Export WebM").click()
    assert result.value.path().read_bytes().startswith(bytes.fromhex("1a45dfa3"))
    page.get_by_role("button", name="Verify audit").click()
    expect(page.locator("#record")).to_contain_text("4 entries verified.")


def account_run(browser, url, server, folder):
    invite = "test-invitation-code"
    password = "test-password-not-a-real-secret"
    database_url = os.environ.get("FORENX_E2E_DATABASE_URL")
    server.accounts = Accounts(folder, invite, database_url)
    page = browser.new_page()
    page.goto(url)
    expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible()

    def sign_in(email, signup=False):
        if signup:
            page.get_by_role("button", name="Create an account").click()
            page.get_by_label("Invitation code").fill(invite)
        page.get_by_label("Email").fill(email)
        page.get_by_label("Password", exact=True).fill(password)
        page.get_by_role("button", name="Create account" if signup else "Sign in", exact=True).click()
        expect(page.get_by_role("heading", name="Cases", exact=True)).to_be_visible()

    sign_in("examiner-a@example.com", signup=True)
    page.get_by_role("button", name="New case").click()
    page.get_by_label("Case name").fill("Examiner A evidence")
    page.get_by_role("button", name="Create case").click()
    page.get_by_role("link", name="Open case: Examiner A evidence").click()
    expect(page.locator("#workspaceCase")).to_have_text("Examiner A evidence")
    expect(page.locator("#importAction")).to_be_visible()
    page.locator("#upload").set_input_files({"name": "private.png", "mimeType": "image/png", "buffer": png(fixture())})
    expect(page.locator("#viewNote")).to_contain_text("private.png")
    evidence_id = page.request.get(url + "/api/cases").json()[0]["id"]
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible()
    assert page.request.get(url + "/api/cases").status == 401

    sign_in("examiner-b@example.com", signup=True)
    assert page.request.get(url + "/api/investigations").json() == []
    assert page.request.get(url + f"/api/cases/{evidence_id}/source").status == 404
    assert page.request.get(url + f"/api/cases/{evidence_id}/audit").status == 404
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible()

    # Reopen the database with new store objects, as a server restart would do.
    restart_folder = folder / "new-instance" if database_url else folder
    server.accounts = Accounts(restart_folder, invite, database_url)
    sign_in("examiner-a@example.com")
    page.get_by_role("link", name="Open case: Examiner A evidence").click()
    expect(page.locator("#viewNote")).to_contain_text("private.png")
    assert page.request.get(url + f"/api/cases/{evidence_id}/verify").json()["valid"]
    if database_url:
        assert not restart_folder.exists()
        video_run(page, folder.parent)
    page.close()


def main():
    with TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        path = Path(folder)
        server.store = Store(path / "evidence.sqlite3")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                executable = os.environ.get("FORENX_E2E_BROWSER")
                browser = playwright.chromium.launch(executable_path=executable)
                page = browser.new_page(viewport={"width": 1500, "height": 1000})
                run(page, f"http://127.0.0.1:{server.server_port}")
                screenshot = os.environ.get("FORENX_E2E_SCREENSHOT")
                if screenshot:
                    page.screenshot(path=screenshot, full_page=True)
                video_run(page, path)
                account_run(browser, f"http://127.0.0.1:{server.server_port}", server, path / "accounts")
                browser.close()
        finally:
            server.shutdown()
            thread.join()
    print("Browser E2E passed: image and video workflows, account sign-in, evidence isolation, and case reopening.")


if __name__ == "__main__":
    main()
