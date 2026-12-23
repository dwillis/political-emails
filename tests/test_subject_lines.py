import json

import build_site
from subject_lines import build_history, subject_id, words


def test_normalization():
    assert words("📎 What’s   going ON?!") == words("What's going on")
    assert words("You have (5) missed messages:") == words("You have 5 missed messages")
    assert words("Give $5") != words("Give $50")
    assert words("🚨") != words("‼️")


def test_exact_variants_and_representatives_are_deterministic():
    records = [
        ("Are you still with me?", "2025-05-03", "c"),
        ("Are you still with me?", "2025-05-01", "a"),
        ("Are you STILL with me??", "2025-05-01", "b"),
        ("Are you still with us?", "2025-04-01", "d"),
    ]
    rows = build_history(records)
    assert rows == build_history(reversed(records))
    assert [r["subject"] for r in rows] == [records[i][0] for i in (0, 2, 3)]
    assert rows[0]["uses"] == [("2025-05-01", "a"), ("2025-05-03", "c")]
    assert [r["normalized"] for r in rows] == [0, 0, 2]
    assert [r["near"] for r in rows] == [0, 0, 0]
    assert rows[2]["change"] == "me → us"


def test_near_match_only_direct_edits_and_no_short_or_reordered_merges():
    subjects = [
        "Will you join me today", "Will you join me today",
        "Will you join me", "Will you join me today please",
        "Will you join us today", "Will you join us tomorrow",
        "Will you join today me", "Vote for me", "Vote for us",
    ]
    rows = build_history((s, "2026-01-01", str(i)) for i, s in enumerate(subjects))
    edits = {r["subject"]: r.get("change") for r in rows if r["near"] == 0}
    assert edits == {subjects[0]: None, subjects[2]: "− today",
                     subjects[3]: "+ please", subjects[4]: "me → us"}
    assert len({r["near"] for r in rows}) == 5


def test_site_build_publishes_linked_histories(tmp_path, monkeypatch):
    data = tmp_path / "data"
    docs = tmp_path / "docs"
    path = data / "2026/01/2026-01-10.jsonl"
    path.parent.mkdir(parents=True)
    records = [
        {"committee": "Alpha", "committee_fec_id": "C12345678", "subject": "Hi", "unique_id": "a"},
        {"committee": "Alpha Inc", "committee_fec_id": "C12345678", "subject": "Hi!", "unique_id": "b"},
        {"committee": "Beta", "subject": "Hi", "unique_id": "c"},
        {"committee": "Beta", "subject": "   "},
        {"committee": "Gamma", "subject": None},
        {"subject": "Hi"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    monkeypatch.setattr(build_site, "DATA_DIR", data)
    monkeypatch.setattr(build_site, "DOCS_DIR", docs)
    monkeypatch.setattr(build_site, "DOWNLOADS_DIR", docs / "downloads")
    build_site.main()
    committees = json.loads((docs / "committees.json").read_text())["committees"]
    histories = {
        c["subject_id"]: json.loads((docs / "subjects" / (c["subject_id"] + ".json")).read_text())
        for c in committees
    }
    assert len(histories) == 3
    assert [r["uses"] for r in histories["C12345678"]] == [
        [["2026-01-10", "a"]], [["2026-01-10", "b"]]]
    assert histories[subject_id("beta")][0]["uses"] == [["2026-01-10", "c"]]
    assert histories[subject_id("gamma")] == []
    assert 'subjects.html?c=' in (docs / "committees.html").read_text()
    html = (docs / "subjects.html").read_text()
    assert build_site.SEARCH_URL + "/emails/emails/" in html
    assert "__CSS__" not in html


def test_explorer_persistence_and_heatmap():
    """Exercise the client calculations with local fixtures, including a zero month."""
    import pytest
    playwright = pytest.importorskip("playwright.sync_api")

    history = build_history([
        ("Will you join us?", "2024-01-31", "a"),
        ("Will you join us?", "2024-01-31", "b"),
        ("Will you join US?!", "2024-03-01", "c"),
        ("Will you join me?", "2024-03-02", "d"),
    ])
    committee = {"name": "Test PAC", "subject_id": "example", "total": 4}
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", lambda route: route.abort())
        page.route("**/subjects.html", lambda route: route.fulfill(
            content_type="text/html", body=build_site.generate_subjects_html("2026-01-01")))
        page.route("**/committees.json", lambda route: route.fulfill(json={"committees": [committee]}))
        page.route("**/subjects/example.json", lambda route: route.fulfill(json=history))
        page.goto("http://archive.test/subjects.html")
        page.wait_for_selector(".row")
        assert page.locator(".row").first.locator("td").all_text_contents() == [
            "Will you join us?", "2024-01-31", "2024-03-01", "3", "2", "2", "30", "2"]
        page.locator(".toggle").first.click()
        assert page.locator(".heat td").all_text_contents() == ["2", "", "", "", "", "1"]
        assert page.locator(".messages a").count() == 3
        page.get_by_text("Exact", exact=True).click()
        assert page.locator(".row").count() == 3
        page.locator('[data-sort="emails"]').click()
        assert page.locator(".row").first.locator("td").nth(3).inner_text() == "1"
        page.get_by_text("Near match", exact=True).click()
        page.locator("#filter").fill("join me")
        assert page.locator(".row").count() == 1
        page.locator(".toggle").click()
        assert page.locator("mark").inner_text() == "us → me"
        assert page.locator(".messages a").count() == 4
        browser.close()
