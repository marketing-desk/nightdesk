import pytest
from nightdesk import llm, mail


@pytest.fixture(autouse=True)
def no_real_searches(monkeypatch):
    """No test may search the web. A draft holds no claims unless the test says so."""
    monkeypatch.setattr(llm, "search", lambda *a, **k: (dict(claims=[]), set()))


@pytest.fixture(autouse=True)
def no_real_emails(monkeypatch):
    monkeypatch.setattr(mail, "BASE", "http://127.0.0.1:9")
    monkeypatch.setattr(mail.sender, "__defaults__", ("http://127.0.0.1:9",))
