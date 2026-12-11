import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

import pytest
from PIL import Image


def test_install_manifest_and_shortcuts(client, make_user, login):
    response = client.get("/manifest.json")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()
    assert manifest["id"] == manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#ffffff"
    assert manifest["start_url"] == "/today"
    assert "maskable" in {purpose for icon in manifest["icons"] for purpose in icon["purpose"].split()}
    for icon in manifest["icons"]:
        with Image.open(BytesIO(client.get(icon["src"]).content)) as image:
            assert image.format == "PNG"
            assert icon["sizes"] == f"{image.width}x{image.height}"
    assert client.get(manifest["start_url"], follow_redirects=False).status_code in (302, 303, 307)
    login(make_user("install-pwa").username)
    for item in manifest["shortcuts"]:
        assert client.get(item["url"], follow_redirects=False).status_code == 200


@pytest.fixture
def pwa_origin(client):
    # A service worker needs a real secure context. Serve only these public test
    # fixtures on an ephemeral loopback port, never application or user data.
    worker = client.get("/service-worker.js")
    assert "no-store" in worker.headers["cache-control"]
    install = Path("app/templates/_install_app.html").read_text(encoding="utf-8")
    page = f"""<meta charset="utf-8"><style>.hidden {{display:none}}</style>
        <h1>Приватная страница</h1>{install}
        <script>navigator.serviceWorker.register('/service-worker.js')</script>"""

    # Chromium's page-level network emulation can leave workers online.
    disconnected = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if disconnected.is_set():
                self.close_connection = True
                return
            is_worker = urlsplit(self.path).path == "/service-worker.js"
            self.send_response(200)
            self.send_header("Content-Type", worker.headers["content-type"] if is_worker else "text/html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(worker.content if is_worker else page.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", disconnected
        finally:
            server.shutdown()
            thread.join()


def launch_chromium(manager, playwright):
    executable = manager.chromium.executable_path
    if not Path(executable).is_file():
        executable = shutil.which("google-chrome") or shutil.which("chromium")
    try:
        return manager.chromium.launch(headless=True, executable_path=executable)
    except playwright.Error as exc:
        pytest.skip(f"Chromium browser is unavailable: {exc}")


def test_mobile_gesture_area(client, make_user, login):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as manager:
        browser = launch_chromium(manager, playwright)
        try:
            height = 860
            page = browser.new_page(
                viewport={"width": 400, "height": height}, is_mobile=True, has_touch=True, color_scheme="light"
            )
            page.set_default_timeout(4000)
            cdp = page.context.new_cdp_session(page)

            def set_inset(bottom, maximum):
                cdp.send("Emulation.setSafeAreaInsetsOverride", {"insets": {"bottom": bottom, "bottomMax": maximum}})

            try:
                set_inset(0, 36)
            except playwright.Error as exc:
                if "wasn't found" in str(exc):
                    pytest.skip("Chromium lacks safe-area emulation")
                raise

            def serve(route):
                path = urlsplit(route.request.url).path
                if route.request.resource_type == "document" or path.startswith("/static/"):
                    response = client.get(path)
                    route.fulfill(content_type=response.headers["content-type"], body=response.content)
                else:
                    route.fulfill(json={})

            def check_edge(color, bottom):
                assert page.locator('meta[name="theme-color"]').get_attribute("content") == color
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                with Image.open(BytesIO(page.screenshot())) as image:
                    edge = image.crop((0, image.height - max(1, bottom), image.width, image.height))
                    assert edge.convert("RGB").getcolors() == [(edge.width * edge.height, tuple(bytes.fromhex(color[1:])))]

            page.route("**/*", serve)
            page.route_web_socket("**/*", lambda socket: None)
            page.goto("http://home.test/login")
            check_edge("#f6f7f9", 0)
            login(make_user("mobile").username)
            page.goto("http://home.test/income")
            page.locator('.income-form input[name="title"]').focus()
            dock = page.locator(".app-navigation")
            initial_top = dock.bounding_box()["y"]
            # The current inset can change as browser controls slide away.
            # Some browsers only supply the current inset, without a maximum.
            for bottom, maximum in [(0, 36), (24, 36), (36, 36), (24, 0)]:
                set_inset(bottom, maximum)
                assert dock.is_visible()
                assert dock.bounding_box()["y"] == initial_top - bottom
                assert page.locator(".nav-link").evaluate_all(
                    "(links, limit) => links.every(link => link.getBoundingClientRect().bottom <= limit)", height - bottom
                )
                check_edge("#ffffff", bottom)
            page.locator(".nav-toggle").click()
            menu_bottom = page.locator(".nav-menu").evaluate("el => el.getBoundingClientRect().bottom")
            assert menu_bottom == dock.bounding_box()["y"]
            page.locator(".nav-toggle").click()
            page.locator("#themeToggle").click()
            check_edge("#191f2d", 24)

            page.goto("http://home.test/settings")
            page.locator("[data-palette-preview] summary").first.click()
            page.locator('[name="color_surface"]').fill("#deeef7")
            check_edge("#deeef7", 24)

            make_user("contact")
            chat = client.post("/chats", data={"username": "contact"}, follow_redirects=False)
            page.goto("http://home.test" + chat.headers["location"])
            assert dock.is_hidden()
            assert page.locator(".send-btn").evaluate("el => el.getBoundingClientRect().bottom") <= height - 24
            check_edge("#ffffff", 24)
        finally:
            browser.close()


def test_mobile_install_and_network_recovery(pwa_origin):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as manager:
        browser = launch_chromium(manager, playwright)
        try:
            page = browser.new_page(viewport={"width": 320, "height": 640}, color_scheme="dark")
            origin, disconnected = pwa_origin
            url = origin + "/today?notice=private"
            page.goto(url)
            page.wait_for_function("navigator.serviceWorker.ready.then(() => true)", timeout=5000)
            page.evaluate("""() => {
                const event = new Event('beforeinstallprompt', {cancelable: true});
                event.prompt = () => window.installRequested = true;
                event.userChoice = Promise.resolve({outcome: 'accepted'});
                window.dispatchEvent(event);
            }""")
            page.locator("#installButton").click()
            assert page.evaluate("window.installRequested")
            assert page.locator("#installApp").is_hidden()
            page.reload()
            assert page.evaluate("Boolean(navigator.serviceWorker.controller)")

            disconnected.set()
            page.context.set_offline(True)
            page.reload()
            assert page.locator("h1").inner_text() == "Нет подключения"
            assert "private" not in page.content() and "Приватная страница" not in page.content()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("caches.keys()") == []
            for method in ("GET", "POST"):
                assert page.evaluate(
                    "method => fetch('/api/example', {method}).then(() => false, () => true)", method
                )
            disconnected.clear()
            page.context.set_offline(False)
            page.get_by_text("Приватная страница").wait_for(timeout=5000)
            assert page.url == url
        finally:
            browser.close()
