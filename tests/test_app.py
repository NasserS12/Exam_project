import json
import os
import re
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import db
from app import app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://test:test@127.0.0.1:5433/test"
)
TEST_CONTENT = Path(__file__).parent / "content"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    db.init_db(reset=True, content_dir=TEST_CONTENT)
    app.config["SECRET_KEY"] = "test-secret-key"
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", False)
    return app.test_client()


@pytest.fixture
def logged_in(client):
    register_user(client)
    login_user(client)


def register_user(client, username="nasser", password="mypassword123"):
    return client.post("/register", data={"username": username, "password": password})


def submit(client, chapter_id, answers, **kwargs):
    """Open the quiz page like a browser does, then send the answers."""
    page = client.get(f"/chapters/{chapter_id}").get_data(as_text=True)
    ticket = re.search(r'name="attempt" value="([^"]+)"', page).group(1)
    return client.post(
        f"/chapters/{chapter_id}", data={**answers, "attempt": ticket}, **kwargs
    )


def test_csrf_blocks_forged_request(client, monkeypatch):
    register_user(client)
    login_user(client)

    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    response = client.post("/chapters/1", data={"q1": "21", "q2": "80"})
    assert response.status_code == 400

    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    conn.close()
    assert count == 0


def test_login_success_shows_username(client):
    register_user(client)
    response = client.post(
        "/login",
        data={"username": "nasser", "password": "mypassword123"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "مرحباً nasser" in response.get_data(as_text=True)


def test_logout_clears_session(client):
    register_user(client)
    client.post("/login", data={"username": "nasser", "password": "mypassword123"})
    response = client.post("/logout", follow_redirects=True)
    assert "مرحباً nasser" not in response.get_data(as_text=True)
    assert 'href="/login"' in response.get_data(as_text=True)


def test_tampered_session_is_ignored(client):
    client.set_cookie("session", "fake-session-value")
    response = client.get("/")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "ذاكر موادك" in page
    assert "مرحباً" not in page


def test_session_expires_after_two_hours_idle(client):
    register_user(client)
    login_user(client)
    cookie = client.get_cookie("session")
    assert cookie.expires is not None

    future = time.time() + 2 * 60 * 60 + 60
    with patch("itsdangerous.timed.time.time", return_value=future):
        client.set_cookie("session", cookie.value)
        page = client.get("/").get_data(as_text=True)
    assert "مرحباً" not in page


def test_session_stays_active_before_timeout(client):
    register_user(client)
    login_user(client)
    cookie = client.get_cookie("session")

    future = time.time() + 60 * 60
    with patch("itsdangerous.timed.time.time", return_value=future):
        client.set_cookie("session", cookie.value)
        page = client.get("/").get_data(as_text=True)
    assert "مرحباً nasser" in page


def test_login_wrong_password(client):
    register_user(client)
    response = client.post(
        "/login", data={"username": "nasser", "password": "Wornspass"}
    )
    assert response.status_code == 401
    assert "اسم المستخدم أو كلمة المرور غير صحيحة" in response.get_data(as_text=True)


def test_login_unknown_username(client):
    response = client.post(
        "/login", data={"username": "nobody", "password": "mypassword123"}
    )
    assert response.status_code == 401
    assert "اسم المستخدم أو كلمة المرور غير صحيحة" in response.get_data(as_text=True)


def test_logout_requires_post(client):
    response = client.get("/logout")
    assert response.status_code == 405


def test_home_returns_200(client, logged_in):
    response = client.get("/")
    assert response.status_code == 200
    assert "اختر الفصل وابدأ الاختبار" in response.get_data(as_text=True)


def test_unknown_route_returns_404(client):
    response = client.get("/test")
    assert response.status_code == 404


def test_about_returns_200(client):
    response = client.get("/about")
    assert response.status_code == 200
    assert "منصة اختبارات لمراجعة المواد" in response.get_data(as_text=True)
    assert "Test subject" in response.get_data(as_text=True)


def test_subject_page_lists_chapters(client, logged_in):
    response = client.get("/subjects/1")
    assert response.status_code == 200
    assert "اختر الفصل اللي تبي تذاكره" in response.get_data(as_text=True)
    assert "Cryptography" in response.get_data(as_text=True)


def test_subject_page_shows_real_chapter_numbers(client, logged_in):
    # Subject 1 has chapters 1 and 2. Add chapter 5, so chapters 3 and 4 are missing.
    conn = db.get_connection()
    chapter_id = conn.execute(
        "INSERT INTO chapters (subject_id, name, position) VALUES (1, %s, 5) "
        "RETURNING id",
        ("Chapter Five",),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO questions (chapter_id, text, option_1, option_2, answer) "
        "VALUES (%s, 'Test question five', 'a', 'b', 'a')",
        (chapter_id,),
    )
    conn.commit()
    conn.close()

    page = client.get("/subjects/1").get_data(as_text=True)
    badges = re.findall(r'<span class="tone-icon">(\d+)</span>', page)
    assert badges == ["1", "2", "5"]


EXTRA_TITLE = "قسم إضافي: أسئلة الواجبات والتقييم"
PRACTICE_TITLE = "قسم إضافي: أسئلة تدريبية"


def add_special_section(position=99, title=EXTRA_TITLE):
    """Add a special section (99 = extra, 100 and up = practice) with one question."""
    conn = db.get_connection()
    chapter_id = conn.execute(
        "INSERT INTO chapters (subject_id, name, position) VALUES (1, %s, %s) "
        "RETURNING id",
        (title, position),
    ).fetchone()["id"]
    question_id = conn.execute(
        "INSERT INTO questions (chapter_id, text, option_1, option_2, answer) "
        "VALUES (%s, 'Extra question', 'a', 'b', 'a') RETURNING id",
        (chapter_id,),
    ).fetchone()["id"]
    conn.commit()
    conn.close()
    return chapter_id, question_id


def test_extra_section_shows_star_and_comes_last(client, logged_in):
    chapter_id, _ = add_special_section()
    page = client.get("/subjects/1").get_data(as_text=True)

    cards = re.findall(r'href="/chapters/(\d+)"', page)
    assert cards[-1] == str(chapter_id)
    last_card = page[page.index(f'href="/chapters/{chapter_id}"') - 200 :]
    assert "card-extra" in last_card
    assert "⭐" in last_card
    assert re.findall(r'<span class="tone-icon">(\d+)</span>', page) == ["1", "2"]


def test_extra_section_is_not_counted_as_chapter(client, logged_in):
    chapter_id, question_id = add_special_section()
    submit(client, chapter_id, {f"q{question_id}": "a"})
    page = client.get("/").get_data(as_text=True)

    assert "2 فصول · 4 سؤال" in page
    assert "خلصت 0 من 2 فصول" in page


def test_home_last_result_shows_subject_name(client, logged_in):
    chapter_id, question_id = add_special_section()
    submit(client, chapter_id, {f"q{question_id}": "a"})
    page = client.get("/").get_data(as_text=True)

    box = page[page.index("آخر اختبار") :]
    assert box.index("Test subject") < box.index(EXTRA_TITLE)


def test_practice_section_shows_its_icon_after_extra(client, logged_in):
    practice_id, _ = add_special_section(100, PRACTICE_TITLE)
    extra_id, _ = add_special_section()
    page = client.get("/subjects/1").get_data(as_text=True)

    cards = re.findall(r'href="/chapters/(\d+)"', page)
    assert cards[-2:] == [str(extra_id), str(practice_id)]
    practice_card = page[page.index(f'href="/chapters/{practice_id}"') - 200 :]
    assert "card-practice" in practice_card
    assert "📝" in practice_card
    assert "⭐" not in practice_card
    assert re.findall(r'<span class="tone-icon">(\d+)</span>', page) == ["1", "2"]


def test_practice_parts_show_in_order_and_are_not_chapters(client, logged_in):
    # Add the five parts out of order; the page must sort them by position.
    parts = {}
    for position in (103, 101, 104, 100, 102):
        title = f"{PRACTICE_TITLE} ({position - 99})"
        parts[position], _ = add_special_section(position, title)
    page = client.get("/subjects/1").get_data(as_text=True)

    cards = re.findall(r'href="/chapters/(\d+)"', page)
    assert cards[-5:] == [str(parts[position]) for position in range(100, 105)]
    assert page.count("card-practice") == 5
    assert page.count("📝") == 5
    home = client.get("/").get_data(as_text=True)
    assert "2 فصول · 8 سؤال" in home


def test_new_practice_part_gets_note_icon_without_code_change(client, logged_in):
    # A sixth part at position 105 must show the practice icon, not the star.
    part_id, _ = add_special_section(105, f"{PRACTICE_TITLE} (6)")
    page = client.get("/subjects/1").get_data(as_text=True)

    card = page[page.index(f'href="/chapters/{part_id}"') - 200 :]
    assert "card-practice" in card
    assert "📝" in card
    assert "⭐" not in card
    home = client.get("/").get_data(as_text=True)
    assert "2 فصول · 4 سؤال" in home


def test_practice_section_is_not_counted_as_chapter(client, logged_in):
    chapter_id, question_id = add_special_section(100, PRACTICE_TITLE)
    submit(client, chapter_id, {f"q{question_id}": "a"})
    page = client.get("/").get_data(as_text=True)

    assert "2 فصول · 4 سؤال" in page
    assert "خلصت 0 من 2 فصول" in page


def test_missing_subject_returns_404(client, logged_in):
    response = client.get("/subjects/999")
    assert response.status_code == 404


def test_old_chapters_page_redirects_home(client):
    response = client.get("/chapters")
    assert response.status_code == 302
    assert response.headers["Location"] == "/"


def test_home_links_to_subject(client, logged_in):
    response = client.get("/")
    assert response.status_code == 200
    assert 'href="/subjects/1"' in response.get_data(as_text=True)


def test_chapter_page_shows_questions(client, logged_in):
    response = client.get("/chapters/1")
    assert response.status_code == 200
    assert "وش المنفذ الافتراضي" in response.get_data(as_text=True)


def test_missing_chapter_returns_404(client, logged_in):
    response = client.get("/chapters/999")
    assert response.status_code == 404


def test_subject_page_links_to_chapter(client, logged_in):
    response = client.get("/subjects/1")
    assert response.status_code == 200
    assert 'href="/chapters/1"' in response.get_data(as_text=True)


def test_chapter_quiz_one_wrong_answer(client, logged_in):
    response = submit(client, 1, {"q1": "21", "q2": "443"}, follow_redirects=True)
    assert response.status_code == 200
    assert "إجابة خاطئة" in response.get_data(as_text=True)
    assert "إجابة صحيحة" in response.get_data(as_text=True)
    assert "نتيجتك: 1 من 2" in response.get_data(as_text=True)


def test_chapter_quiz_all_answers_correct(client, logged_in):
    response = submit(client, 1, {"q1": "22", "q2": "443"}, follow_redirects=True)
    assert response.status_code == 200
    assert "إجابة صحيحة" in response.get_data(as_text=True)
    assert "إجابة خاطئة" not in response.get_data(as_text=True)
    assert "نتيجتك: 2 من 2" in response.get_data(as_text=True)


def test_chapter_quiz_missing_answer(client, logged_in):
    response = submit(client, 1, {"q1": "22"})
    assert response.status_code == 400
    assert "جاوب على كل الأسئلة من الخيارات" in response.get_data(as_text=True)


def test_chapter_quiz_invalid_answer(client, logged_in):
    response = submit(client, 1, {"q1": "22222222", "q2": "443"})
    assert response.status_code == 400
    assert "جاوب على كل الأسئلة من الخيارات" in response.get_data(as_text=True)


def test_chapter_quiz_all_answers_wrong_shows_zero(client, logged_in):
    response = submit(client, 1, {"q1": "21", "q2": "80"}, follow_redirects=True)
    assert response.status_code == 200
    assert "نتيجتك: 0 من 2" in response.get_data(as_text=True)
    assert "إجابة صحيحة" not in response.get_data(as_text=True)


def test_register_stores_password_hash(client):
    response = client.post(
        "/register", data={"username": "nasser", "password": "mypassword123"}
    )
    assert response.status_code == 200
    assert "تم إنشاء الحساب بنجاح" in response.get_data(as_text=True)

    conn = db.get_connection()
    user = conn.execute(
        "SELECT password_hash FROM users WHERE username = %s", ("nasser",)
    ).fetchone()
    conn.close()

    assert user is not None
    assert user["password_hash"] != "mypassword123"
    assert user["password_hash"].startswith("scrypt:")


def test_register_duplicate_username(client):
    data = {"username": "nasser", "password": "mypassword123"}
    client.post("/register", data=data)
    response = client.post("/register", data=data)
    assert response.status_code == 400
    assert "اسم المستخدم مستخدم" in response.get_data(as_text=True)


def test_register_username_with_space(client):
    response = client.post(
        "/register", data={"username": "nas ser", "password": "mypassword123"}
    )
    assert response.status_code == 400
    assert "اسم المستخدم لازم يبدأ بحرف" in response.get_data(as_text=True)


def test_register_username_starts_with_digit(client):
    response = client.post(
        "/register", data={"username": "1nasser", "password": "mypassword123"}
    )
    assert response.status_code == 400
    assert "اسم المستخدم لازم يبدأ بحرف" in response.get_data(as_text=True)


def test_register_short_password(client):
    response = client.post(
        "/register", data={"username": "nasser", "password": "short"}
    )
    assert response.status_code == 400
    assert "كلمة المرور لازم تكون 8 حروف" in response.get_data(as_text=True)


def test_register_password_only_spaces(client):
    response = client.post(
        "/register", data={"username": "nasser", "password": "          "}
    )
    assert response.status_code == 400
    assert "كلمة المرور لازم تكون 8 حروف" in response.get_data(as_text=True)


def test_login_page_links_to_register(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert 'href="/register"' in response.get_data(as_text=True)


def login_user(client, username="nasser", password="mypassword123"):
    return client.post("/login", data={"username": username, "password": password})


def test_result_saved_for_logged_in_user(client):
    register_user(client)
    login_user(client)
    response = submit(client, 1, {"q1": "22", "q2": "443"}, follow_redirects=True)
    assert "تم حفظ نتيجتك" in response.get_data(as_text=True)

    response = client.get("/results")
    assert response.status_code == 200
    assert "Networking" in response.get_data(as_text=True)
    assert "2 من 2" in response.get_data(as_text=True)


def test_anonymous_user_cannot_submit_quiz(client):
    response = client.post("/chapters/1", data={"q1": "22", "q2": "443"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"

    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    conn.close()
    assert count == 0

    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    conn.close()
    assert count == 0


def test_user_cannot_see_other_users_results(client):
    register_user(client, "alice")
    login_user(client, "alice")
    submit(client, 1, {"q1": "22", "q2": "443"})
    client.post("/logout")

    register_user(client, "bob")
    login_user(client, "bob")
    response = client.get("/results")

    assert response.status_code == 200
    assert "ما حليت أي اختبار للحين" in response.get_data(as_text=True)
    assert "2 من 2" not in response.get_data(as_text=True)


def test_user_cannot_see_other_users_result_page(client):
    register_user(client, "alice")
    login_user(client, "alice")
    submit(client, 1, {"q1": "22", "q2": "443"})
    assert client.get("/chapters/1/result").status_code == 200
    client.post("/logout")

    register_user(client, "bob")
    login_user(client, "bob")
    response = client.get("/chapters/1/result")

    assert response.status_code == 302
    assert response.headers["Location"] == "/chapters/1"
    page = client.get("/chapters/1/result", follow_redirects=True).get_data(
        as_text=True
    )
    assert "نتيجتك" not in page
    assert "checked" not in page


def add_second_subject():
    """Add 'Second subject' with one chapter and one question."""
    conn = db.get_connection()
    subject_id = conn.execute(
        "INSERT INTO subjects (name) VALUES ('Second subject') RETURNING id"
    ).fetchone()["id"]
    chapter_id = conn.execute(
        "INSERT INTO chapters (subject_id, name, position) "
        "VALUES (%s, 'Second chapter', 1) RETURNING id",
        (subject_id,),
    ).fetchone()["id"]
    question_id = conn.execute(
        "INSERT INTO questions (chapter_id, text, option_1, option_2, answer) "
        "VALUES (%s, 'Second question', 'yes', 'no', 'yes') RETURNING id",
        (chapter_id,),
    ).fetchone()["id"]
    conn.commit()
    conn.close()
    return chapter_id, question_id


def set_result_times(times):
    """Give the saved results fixed times, in the order they were saved."""
    conn = db.get_connection()
    ids = [r["id"] for r in conn.execute("SELECT id FROM results ORDER BY id")]
    for result_id, when in zip(ids, times, strict=True):
        conn.execute(
            "UPDATE results SET created_at = %s WHERE id = %s", (when, result_id)
        )
    conn.commit()
    conn.close()


def results_groups(page):
    """Return [(subject, count text, [chapter, ...]), ...] from the results page."""
    groups = []
    for part in page.split('<section class="results-group')[1:]:
        title = re.search(r'class="results-title"[^>]*>([^<]+)<', part).group(1)
        count = re.search(r"عدد الاختبارات: (\d+)", part).group(1)
        rows = re.findall(r"<tr>\s*<td><span dir=\"auto\">([^<]+)</span>", part)
        scores = re.findall(r'class="chip[^"]*">([^<]+)<', part)
        groups.append((title, int(count), list(zip(rows, scores, strict=True))))
    return groups


def test_results_are_grouped_by_subject(client, logged_in):
    second_chapter, second_question = add_second_subject()
    submit(client, 1, {"q1": "21", "q2": "443"})  # oldest: 1 of 2
    submit(client, second_chapter, {f"q{second_question}": "yes"})
    submit(client, 1, {"q1": "22", "q2": "443"})  # newest: 2 of 2
    set_result_times(["2026-01-01 10:00", "2026-01-02 10:00", "2026-01-03 10:00"])

    groups = results_groups(client.get("/results").get_data(as_text=True))

    assert groups == [
        ("Test subject", 2, [("Networking", "2 من 2"), ("Networking", "1 من 2")]),
        ("Second subject", 1, [("Second chapter", "1 من 1")]),
    ]


def test_results_subjects_follow_latest_quiz(client, logged_in):
    second_chapter, second_question = add_second_subject()
    submit(client, 1, {"q1": "22", "q2": "443"})
    submit(client, second_chapter, {f"q{second_question}": "yes"})
    set_result_times(["2026-01-01 10:00", "2026-01-05 10:00"])

    groups = results_groups(client.get("/results").get_data(as_text=True))

    assert [group[0] for group in groups] == ["Second subject", "Test subject"]


def test_results_groups_show_only_own_results(client):
    second_chapter, second_question = add_second_subject()
    register_user(client, "alice")
    login_user(client, "alice")
    submit(client, second_chapter, {f"q{second_question}": "yes"})
    client.post("/logout")

    register_user(client, "bob")
    login_user(client, "bob")
    submit(client, 1, {"q1": "22", "q2": "443"})
    page = client.get("/results").get_data(as_text=True)

    assert results_groups(page) == [("Test subject", 1, [("Networking", "2 من 2")])]
    assert "Second subject" not in page


def test_results_requires_login(client):
    response = client.get("/results")
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"


def test_old_quiz_page_removed(client):
    response = client.get("/quiz")
    assert response.status_code == 404


def test_answers_hidden_until_submitted(client):
    response = client.get("/chapters/1")
    assert "الصح:" not in response.get_data(as_text=True)


def test_wrong_answer_shows_correct_one(client, logged_in):
    response = submit(client, 1, {"q1": "21", "q2": "443"}, follow_redirects=True)
    page = response.get_data(as_text=True)
    assert 'الصح: <strong dir="auto">22</strong>' in page
    assert "صفحة 1 في الكتاب" in page


def test_submitted_quiz_marks_right_and_wrong_options(client, logged_in):
    response = submit(client, 1, {"q1": "21", "q2": "443"}, follow_redirects=True)
    page = response.get_data(as_text=True)
    # q1: picked 21 (wrong), the right one is 22. q2: picked 443 (right).
    assert page.count("is-correct") == 2
    assert page.count("is-wrong") == 1


def test_options_not_marked_before_submitting(client, logged_in):
    page = client.get("/chapters/1").get_data(as_text=True)
    assert "is-correct" not in page
    assert "is-wrong" not in page


def test_true_false_question(client, logged_in):
    page = client.get("/chapters/2").get_data(as_text=True)
    assert page.count('type="radio"') == 2

    response = submit(client, 2, {"q3": "صح"}, follow_redirects=True)
    assert "نتيجتك: 1 من 1" in response.get_data(as_text=True)


def test_loading_content_twice_adds_nothing(client):
    db.init_db(content_dir=TEST_CONTENT)

    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"]
    conn.close()
    assert count == 3


def good_question():
    return {
        "chapter": 1,
        "chapter_title": "Chapter",
        "question": "Q?",
        "options": ["a", "b", "c", "d"],
        "answer": 0,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"question": ""},
        {"options": ["only one"]},
        {"options": ["a", "b", "c", "d", "e"]},
        {"options": ["a", "a", "c", "d"]},
        {"answer": 4},
        {"answer": "0"},
        {"chapter": "1"},
    ],
)
def test_bad_question_is_rejected(change):
    question = {**good_question(), **change}
    with pytest.raises(ValueError):
        db.validate_question(question, "test")


def test_real_content_is_valid():
    folders = [p for p in db.CONTENT_DIR.iterdir() if p.is_dir()]
    assert folders
    for folder in folders:
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        assert info["name"].strip()
        questions = json.loads((folder / "questions.json").read_text(encoding="utf-8"))
        for question in questions:
            db.validate_question(question, folder.name)


@pytest.mark.parametrize("url", ["/subjects/1", "/chapters/1", "/results"])
def test_protected_pages_need_login(client, url):
    response = client.get(url)
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"


def test_security_headers_on_every_page(client):
    response = client.get("/login")
    headers = response.headers
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_home_shows_progress_and_last_result(client, logged_in):
    submit(client, 1, {"q1": "22", "q2": "80"})
    page = client.get("/").get_data(as_text=True)
    assert "خلصت 1 من 2 فصول" in page
    assert "1/2" in page


def test_subject_page_shows_best_score(client, logged_in):
    submit(client, 1, {"q1": "22", "q2": "80"})
    submit(client, 1, {"q1": "21", "q2": "80"})
    page = client.get("/subjects/1").get_data(as_text=True)
    assert "أفضل نتيجة 1/2" in page


def test_visitor_sees_landing_page(client):
    page = client.get("/").get_data(as_text=True)
    assert "ذاكر موادك" in page
    assert 'href="/register"' in page
    assert "Test subject" not in page


def test_english_text_is_left_to_right():
    from app import is_ltr

    assert is_ltr("I ______ a book.")
    assert not is_ltr("ما هو أمن البرمجيات؟")
    assert not is_ltr("Firefox متصفح")


def test_page_title_includes_site_name(client):
    page = client.get("/login").get_data(as_text=True)
    assert "<title>تسجيل الدخول · منصة الاختبارات</title>" in page

    page = client.get("/").get_data(as_text=True)
    assert "<title>منصة الاختبارات</title>" in page


def count_results():
    conn = db.get_connection()
    count = conn.execute("SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    conn.close()
    return count


def test_submit_redirects_to_result_page(client, logged_in):
    response = submit(client, 1, {"q1": "22", "q2": "443"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/chapters/1/result"


def test_refreshing_result_does_not_save_again(client, logged_in):
    submit(client, 1, {"q1": "21", "q2": "443"})
    assert count_results() == 1

    for _ in range(3):
        response = client.get("/chapters/1/result")
        assert response.status_code == 200
        assert "نتيجتك: 1 من 2" in response.get_data(as_text=True)

    assert count_results() == 1


def test_result_page_keeps_chosen_answers(client, logged_in):
    submit(client, 1, {"q1": "21", "q2": "443"})
    page = client.get("/chapters/1/result").get_data(as_text=True)
    assert page.count("checked") == 2
    assert 'value="21" checked' in page
    assert 'value="443" checked' in page


def test_retaking_quiz_saves_new_result(client, logged_in):
    submit(client, 1, {"q1": "21", "q2": "443"})
    submit(client, 1, {"q1": "22", "q2": "443"})
    assert count_results() == 2
    page = client.get("/chapters/1/result").get_data(as_text=True)
    assert "نتيجتك: 2 من 2" in page


def test_result_page_without_quiz_goes_to_quiz(client, logged_in):
    response = client.get("/chapters/1/result")
    assert response.status_code == 302
    assert response.headers["Location"] == "/chapters/1"


def test_result_page_for_other_chapter_goes_to_quiz(client, logged_in):
    submit(client, 1, {"q1": "22", "q2": "443"})
    response = client.get("/chapters/2/result")
    assert response.status_code == 302
    assert response.headers["Location"] == "/chapters/2"


def test_result_page_requires_login(client):
    response = client.get("/chapters/1/result")
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"


def test_invalid_answer_keeps_other_choices(client, logged_in):
    response = submit(client, 1, {"q1": "22"})
    assert response.status_code == 400
    assert 'value="22" checked' in response.get_data(as_text=True)


def test_submitting_same_attempt_again_saves_once(client, logged_in):
    page = client.get("/chapters/1").get_data(as_text=True)
    ticket = re.search(r'name="attempt" value="([^"]+)"', page).group(1)
    data = {"q1": "21", "q2": "443", "attempt": ticket}

    first = client.post("/chapters/1", data=data)
    second = client.post("/chapters/1", data=data)

    assert first.headers["Location"] == "/chapters/1/result"
    assert second.status_code == 302
    assert second.headers["Location"] == "/chapters/1/result"
    assert count_results() == 1


def test_submit_without_ticket_saves_nothing(client, logged_in):
    response = client.post("/chapters/1", data={"q1": "22", "q2": "443"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/chapters/1"
    assert count_results() == 0


def test_ticket_from_other_chapter_saves_nothing(client, logged_in):
    page = client.get("/chapters/2").get_data(as_text=True)
    ticket = re.search(r'name="attempt" value="([^"]+)"', page).group(1)
    client.post("/chapters/1", data={"q1": "22", "q2": "443", "attempt": ticket})
    assert count_results() == 0


def test_two_open_tabs_both_save(client, logged_in):
    tab1 = client.get("/chapters/1").get_data(as_text=True)
    tab2 = client.get("/chapters/1").get_data(as_text=True)
    for page in (tab1, tab2):
        ticket = re.search(r'name="attempt" value="([^"]+)"', page).group(1)
        client.post("/chapters/1", data={"q1": "22", "q2": "443", "attempt": ticket})
    assert count_results() == 2


def test_missing_answer_keeps_ticket_usable(client, logged_in):
    page = client.get("/chapters/1").get_data(as_text=True)
    ticket = re.search(r'name="attempt" value="([^"]+)"', page).group(1)
    error = client.post("/chapters/1", data={"q1": "22", "attempt": ticket})
    assert error.status_code == 400
    assert f'value="{ticket}"' in error.get_data(as_text=True)

    client.post("/chapters/1", data={"q1": "22", "q2": "443", "attempt": ticket})
    assert count_results() == 1


def test_result_page_is_view_only(client, logged_in):
    page = submit(client, 1, {"q1": "21", "q2": "443"}, follow_redirects=True).get_data(
        as_text=True
    )
    assert '<form class="quiz-form' not in page
    assert "سلّم الإجابات" not in page
    assert page.count("disabled") == 8
    assert 'href="/chapters/1">أعد الاختبار</a>' in page


def test_retake_saves_new_result(client, logged_in):
    submit(client, 1, {"q1": "21", "q2": "443"})
    submit(client, 1, {"q1": "21", "q2": "443"})
    assert count_results() == 2
