"""Console sign-in: the session cookie, the password check and the brake on guessing."""
import time

from app import auth


def test_cookie_round_trip_and_expiry():
    now = 1_800_000_000.0
    c = auth.issue(now)
    assert auth.valid(c, now + 60) and auth.valid(c, now + auth.SESSION_HOURS * 3600 - 1)
    assert not auth.valid(c, now + auth.SESSION_HOURS * 3600 + 1)


def test_tampered_or_malformed_cookies_are_refused():
    c = auth.issue()
    exp, sig = c.split(".")
    assert not auth.valid(f"{int(exp) + 99999}.{sig}")            # extending the expiry breaks the signature
    assert not auth.valid(f"{exp}.{'0' * len(sig)}")
    for bad in (None, "", "abc", "123", ".", "x.y", f"{exp}."):
        assert not auth.valid(bad)


def test_password_check(monkeypatch):
    monkeypatch.setattr(auth, "CONSOLE_PASSWORD", "s3cret-pass")
    assert auth.password_ok("s3cret-pass") and not auth.password_ok("s3cret-pasS") and not auth.password_ok("")
    assert not auth.uses_default_password()
    monkeypatch.setattr(auth, "CONSOLE_PASSWORD", "change-me-admin")
    assert auth.uses_default_password()
    monkeypatch.setattr(auth, "CONSOLE_PASSWORD", "")
    assert not auth.password_ok("")                                 # an empty configured password never signs anyone in


def test_five_wrong_tries_lock_that_address_for_five_minutes():
    who, now = "203.0.113.9", time.time()
    auth.clear_failures(who)
    for i in range(auth.MAX_FAILS):
        assert not auth.locked_out(who, now + i)
        auth.record_failure(who, now + i)
    assert auth.locked_out(who, now + 10) and not auth.locked_out("203.0.113.10", now + 10)
    assert not auth.locked_out(who, now + auth.FAIL_WINDOW_S + 10)   # the window passes
    auth.record_failure(who, now + 20)
    auth.clear_failures(who)
    assert not auth.locked_out(who, now + 21)                         # a correct sign-in clears the count


def test_a_window_allows_so_many_per_key_then_refuses_until_time_passes():
    w, t = auth.Window(2, 60), 1_800_000_000.0
    assert w.allow("a", t) and w.allow("a", t + 1) and not w.allow("a", t + 2)
    assert w.allow("b", t + 2)                                        # each key has its own count
    assert not w.allow("a", t + 60)                                   # a refused try does not extend the wait, and the first is still inside
    assert w.allow("a", t + 60.5) and not w.allow("a", t + 60.6)      # the first has left the window; the second (t + 1) has not
    assert w.allow("a", t + 62)


def test_a_window_forgets_keys_that_went_quiet():
    w, t = auth.Window(1, 60, max_keys=100), 1_800_000_000.0
    for i in range(250):
        assert w.allow(f"k{i}", t)
    assert w.allow("later", t + 120)
    assert len(w._hits) <= 100


# ---------------------------------------------------------------- published default secrets

REAL = {"ADMIN_TOKEN": "n0t-a-default-admin-token", "PII_KEY": "k" * 32, "PII_PEPPER": "p" * 32}


def test_secrets_left_on_a_published_default_are_named():
    from app import config
    assert config.default_secrets(REAL) == []
    assert config.default_secrets({**REAL, "PII_KEY": "dev-only-key-change-me"}) == ["PII_KEY"]
    assert config.default_secrets({"ADMIN_TOKEN": "change-me-admin", "PII_KEY": "", "PII_PEPPER": "dev-only-pepper-change-me"}) == ["ADMIN_TOKEN", "PII_KEY", "PII_PEPPER"]


def test_a_public_deployment_is_refused_on_default_secrets_and_a_local_one_is_only_told():
    import pytest

    from app import config
    weak = {**REAL, "PII_KEY": "dev-only-key-change-me"}
    with pytest.raises(RuntimeError, match="PII_KEY"):
        config.check_secrets("https://d.example.in", weak)
    assert config.check_secrets("", weak) == ["PII_KEY"]              # nobody else can reach it: reported, not refused
    assert config.check_secrets("https://d.example.in", REAL) == []


def test_neither_the_api_nor_the_worker_starts_public_on_default_secrets(monkeypatch):
    import pytest
    from starlette.testclient import TestClient

    from app import config, main, worker

    def opened():
        raise AssertionError("the database pool was opened before the secrets were checked")

    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://d.example.in")
    monkeypatch.setattr(config, "PII_KEY", "dev-only-key-change-me")
    monkeypatch.setattr(main, "open_pool", opened)
    monkeypatch.setattr(worker, "open_pool", opened)
    with pytest.raises(RuntimeError, match="PII_KEY"):
        with TestClient(main.app):
            pass
    with pytest.raises(RuntimeError, match="PII_KEY"):
        worker.main()
