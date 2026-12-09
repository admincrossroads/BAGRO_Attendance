"""The sign-in page that replaced the browser's password popup."""
from fastapi.testclient import TestClient

from app import auth
from app.main import app


def client_from(ip):
    return TestClient(app, headers={"x-forwarded-for": ip})


def test_login_page_and_wrong_password():
    with client_from("10.0.0.1") as c:
        page = c.get("/login")
        assert page.status_code == 200 and 'name="password"' in page.text
        bad = c.post("/login", data={"username": "admin", "password": "nope"})
        assert bad.status_code == 401 and "Wrong username or password" in bad.text
        assert auth.COOKIE not in c.cookies
        assert c.get("/members", follow_redirects=False).status_code == 303


def test_lockout_after_repeated_failures():
    with client_from("10.0.0.2") as c:
        for _ in range(auth.MAX_FAILURES):
            c.post("/login", data={"username": "admin", "password": "x"})
        locked = c.post("/login", data={"username": "admin", "password": "pw"})
        assert locked.status_code == 429 and "Too many wrong attempts" in locked.text


def test_sign_in_and_out():
    with client_from("10.0.0.3") as c:
        r = c.post("/login", data={"username": "admin", "password": "pw", "next": "/members"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/members"
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie
        assert c.get("/members").status_code == 200
        # signed-in visit to /login goes straight back to the dashboard
        assert c.get("/login", follow_redirects=False).status_code == 303
        c.post("/logout")
        assert c.get("/members", follow_redirects=False).status_code == 303


def test_redirect_target_must_be_on_this_site():
    with client_from("10.0.0.4") as c:
        r = c.post("/login", data={"username": "admin", "password": "pw", "next": "//evil.example"}, follow_redirects=False)
        assert r.headers["location"] == "/"


def test_tampered_cookie_is_rejected():
    good = auth.make_token("admin")
    assert auth.read_token(good) == "admin"
    user, exp, sig = good.split("|")
    assert auth.read_token(f"{user}|{int(exp) + 999999}|{sig}") is None
    assert auth.read_token("garbage") is None
