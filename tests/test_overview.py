from datetime import timedelta

from app.models import PlannerItem
from app.timezone import today_msk


def test_login_opens_today_with_personal_agenda(client, db, make_user, login):
    user = make_user("саша")
    other = make_user("other")
    today = today_msk()
    db.add_all([
        PlannerItem(owner_id=user.id, title="Повтор сегодня", scheduled_for=today - timedelta(days=7),
                    recurrence_frequency="weekly", start_time="13:00"),
        PlannerItem(owner_id=user.id, title="Закрытое дело", scheduled_for=today, is_done=True),
        PlannerItem(owner_id=user.id, title="Завтрашний план", scheduled_for=today + timedelta(days=1)),
        PlannerItem(owner_id=other.id, title="Чужой план", scheduled_for=today),
    ])
    db.commit()
    assert login(user.username).headers["location"] == "/today"
    page = client.get("/today")
    assert page.status_code == 200
    assert "Повтор сегодня" in page.text and "13:00" in page.text
    assert all(text not in page.text for text in ("Закрытое дело", "Завтрашний план", "Чужой план"))
    assert 'aria-current="page"' in page.text and 'href="/ai"' in page.text
    assert 'id="installApp"' in client.get("/settings").text
