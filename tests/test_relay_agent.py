import asyncio

from services.agents.relay_agent import extract_emails, find_contact_emails


def test_extract_emails_finds_real_address_and_ignores_noise():
    html = (
        "<html><body>Contact us at hello@acme.example or noreply@acme.example. "
        "Assets: logo@2x.png sprite.svg no-reply@sentry.io</body></html>"
    )
    found = extract_emails(html)
    assert "hello@acme.example" in found
    assert "noreply@acme.example" not in found
    assert not any(e.endswith(".png") or e.endswith(".svg") for e in found)
    assert "no-reply@sentry.io" not in found


def test_extract_emails_empty_html_returns_empty_list():
    assert extract_emails("") == []
    assert extract_emails("<html>no addresses here</html>") == []


def test_extract_emails_rejects_version_pin_false_positive():
    # e.g. an import-map entry like "https://cdn.skypack.dev/stimulus@3.2.2"
    # matches the email regex shape but is not a real address.
    html = "<script type='importmap'>stimulus@3.2.2 turbo@8.0.1</script>"
    assert extract_emails(html) == []


def test_extract_emails_keeps_real_address_alongside_version_strings():
    html = (
        "<html>stimulus@3.2.2 <body>Contact: hello@acme.example</body></html>"
    )
    assert extract_emails(html) == ["hello@acme.example"]


async def _fake_fetch_with_email(url: str) -> tuple[int | None, str, str | None]:
    await asyncio.sleep(0.01)
    if "/contact" in url:
        return 200, "<html>Reach us: sales@widgetco.example</html>", None
    return 200, "<html>Welcome to Widget Co</html>", None


async def _fake_fetch_no_email(url: str) -> tuple[int | None, str, str | None]:
    await asyncio.sleep(0.01)
    return 200, "<html>Nothing to see here</html>", None


async def _fake_fetch_broken(url: str) -> tuple[int | None, str, str | None]:
    raise ConnectionError("unreachable")


async def test_finds_email_on_contact_page_not_homepage():
    candidates = [
        {"company_name": "Widget Co", "website": "https://widgetco.example", "domain": "widgetco.example"}
    ]
    relayed, stats = await find_contact_emails(candidates, fetch_homepage=_fake_fetch_with_email)
    assert relayed[0]["contact_email"] == "sales@widgetco.example"
    assert stats.found == 1
    assert stats.not_found == 0


async def test_no_email_found_leaves_field_null_not_guessed():
    candidates = [
        {"company_name": "Quiet Co", "website": "https://quietco.example", "domain": "quietco.example"}
    ]
    relayed, stats = await find_contact_emails(candidates, fetch_homepage=_fake_fetch_no_email)
    assert relayed[0]["contact_email"] is None
    assert stats.not_found == 1


async def test_fetch_failure_soft_fails_without_crashing_batch():
    candidates = [
        {"company_name": "Broken Co", "website": "https://broken.example", "domain": "broken.example"},
        {"company_name": "Widget Co", "website": "https://widgetco.example", "domain": "widgetco.example"},
    ]

    async def mixed_fetch(url: str) -> tuple[int | None, str, str | None]:
        if "broken" in url:
            raise ConnectionError("down")
        return await _fake_fetch_with_email(url)

    relayed, stats = await find_contact_emails(candidates, fetch_homepage=mixed_fetch)
    assert len(relayed) == 2
    by_name = {r["company_name"]: r for r in relayed}
    assert by_name["Broken Co"]["contact_email"] is None
    assert by_name["Widget Co"]["contact_email"] == "sales@widgetco.example"


async def test_empty_candidates_returns_empty():
    relayed, stats = await find_contact_emails([])
    assert relayed == []
    assert stats.found == 0
