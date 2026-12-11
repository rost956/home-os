from __future__ import annotations

from decimal import Decimal

import pytest

from app.models import ExpenseCategory, ExpenseItem, ExpenseList, ExpenseListShare, ExpenseMerchantRule, WishlistItem


def test_expense_crud_and_analytics_flags(client, db, make_user, login):
    owner = make_user("owner")
    expense_list = ExpenseList(owner_id=owner.id, title="Дом")
    db.add(expense_list)
    db.flush()
    category = ExpenseCategory(expense_list_id=expense_list.id, name="Еда")
    db.add(category)
    db.commit()
    login("owner")

    created = client.post(
        f"/expenses/lists/{expense_list.id}/items",
        data={
            "category_id": category.id,
            "title": "Продукты",
            "amount": "1250,50",
            "expense_date": "2026-09-03",
            "exclude_from_analytics": "1",
            "exclude_from_forecast": "1",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    item = db.query(ExpenseItem).one()
    assert item.amount == Decimal("1250.50")
    assert item.include_in_analytics is False
    assert item.include_in_forecast is False

    updated = client.post(
        f"/expenses/items/{item.id}/update",
        data={
            "category_id": category.id,
            "title": "Продукты и вода",
            "amount": "1300",
            "expense_date": "2026-09-02",
        },
        follow_redirects=False,
    )
    assert updated.status_code == 303
    db.refresh(item)
    assert item.title == "Продукты и вода"
    assert item.include_in_analytics is True
    assert item.include_in_forecast is True


def test_user_cannot_change_another_users_expense(client, db, make_user, login):
    owner = make_user("owner")
    intruder = make_user("intruder")
    expense_list = ExpenseList(owner_id=owner.id, title="Личное")
    db.add(expense_list)
    db.flush()
    category = ExpenseCategory(expense_list_id=expense_list.id, name="Другое")
    db.add(category)
    db.flush()
    item = ExpenseItem(category_id=category.id, title="Секрет", amount=Decimal("100"))
    db.add(item)
    db.commit()
    login(intruder.username)

    response = client.post(
        f"/expenses/items/{item.id}/update",
        data={"category_id": category.id, "title": "Взлом", "amount": "1", "expense_date": "2026-09-03"},
    )
    assert response.status_code == 403
    db.refresh(item)
    assert item.title == "Секрет"


def test_read_only_share_cannot_write(client, db, make_user, login):
    owner = make_user("owner")
    reader = make_user("reader")
    expense_list = ExpenseList(owner_id=owner.id, title="Общий")
    db.add(expense_list)
    db.flush()
    category = ExpenseCategory(expense_list_id=expense_list.id, name="Еда")
    db.add(category)
    db.add(ExpenseListShare(expense_list_id=expense_list.id, user_id=reader.id, can_edit=False))
    db.commit()
    login(reader.username)

    response = client.post(
        f"/expenses/lists/{expense_list.id}/items",
        data={"category_id": category.id, "title": "Нельзя", "amount": "10"},
    )
    assert response.status_code == 403


def test_deleting_expense_unlinks_wishlist(client, db, make_user, login):
    owner = make_user("owner")
    expense_list = ExpenseList(owner_id=owner.id, title="Дом")
    db.add(expense_list)
    db.flush()
    category = ExpenseCategory(expense_list_id=expense_list.id, name="Покупки")
    db.add(category)
    db.flush()
    expense = ExpenseItem(category_id=category.id, title="Кофемолка", amount=Decimal("5000"))
    db.add(expense)
    db.flush()
    wish = WishlistItem(owner_id=owner.id, title="Кофемолка", expense_item_id=expense.id)
    db.add(wish)
    db.commit()
    login(owner.username)

    response = client.post(f"/expenses/items/{expense.id}/delete", follow_redirects=False)
    assert response.status_code == 303
    db.refresh(wish)
    assert wish.expense_item_id is None


@pytest.mark.parametrize("remove_list", [True, False])
def test_deleting_expense_target_removes_only_its_merchant_rules(client, db, make_user, login, remove_list):
    owner = make_user("owner")
    editor = make_user("editor")
    for name in ("Оставить", "Удалить"):
        book = ExpenseList(owner_id=owner.id, title=name)
        category = ExpenseCategory(expense_list=book, name="Еда")
        db.add(category)
        db.flush()
        for actor in (owner, editor):
            db.add(ExpenseMerchantRule(
                owner_id=actor.id, expense_list_id=book.id, category_id=category.id, merchant_key="магазин"
            ))
    db.commit()
    login(owner.username)
    category_id = category.id
    target = f"lists/{book.id}" if remove_list else f"categories/{category.id}"
    response = client.post(f"/expenses/{target}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert db.query(ExpenseList).count() == (1 if remove_list else 2)
    assert db.query(ExpenseCategory).count() == 1
    remaining = db.query(ExpenseMerchantRule).all()
    assert len(remaining) == 2
    assert all(rule.category_id != category_id for rule in remaining)


def test_wishlist_transfer_and_undo_are_idempotent(client, db, make_user, login):
    owner = make_user("owner")
    book = ExpenseList(owner_id=owner.id, title="Дом")
    wish = WishlistItem(owner_id=owner.id, title="Игрушка", status="saving", price=Decimal("210"))
    db.add_all([book, wish])
    db.commit()
    login(owner.username)
    for _ in range(2):
        response = client.post(
            f"/wishlist/{wish.id}/to-expense", data={"expense_list_id": book.id}, follow_redirects=False
        )
        assert response.status_code == 303
    db.refresh(wish)
    assert wish.expense_item_id == db.query(ExpenseItem).one().id
    assert (wish.status, wish.is_done) == ("bought", True)

    for _ in range(2):
        assert client.post(f"/wishlist/{wish.id}/undo-expense", follow_redirects=False).status_code == 303
    db.refresh(wish)
    assert (wish.status, wish.is_done) == ("saving", False)
    assert wish.expense_item_id is None
    assert db.query(ExpenseItem).count() == 0


def test_wishlist_status_and_done_flag_stay_in_sync(client, db, make_user, login):
    make_user("buyer")
    login("buyer")
    client.post("/wishlist", data={"title": "Книга", "status": "bought"}, follow_redirects=False)
    wish = db.query(WishlistItem).one()
    assert wish.is_done
    for done, status in [(False, "want"), (True, "bought")]:
        client.post(f"/wishlist/{wish.id}/toggle", follow_redirects=False)
        db.refresh(wish)
        assert (wish.status, wish.is_done) == (status, done)


def test_monthly_payments_share_one_category_and_cannot_be_charged_by_a_stale_request(db, make_user):
    from datetime import date

    from app.database import SessionLocal
    from app.main import apply_due_recurring_expenses
    from app.models import RecurringExpense, User

    owner = make_user("monthly")
    book = ExpenseList(owner_id=owner.id, title="Дом")
    db.add(book)
    db.flush()
    for name in ("Интернет", "Аренда"):
        db.add(RecurringExpense(
            owner_id=owner.id, expense_list_id=book.id, category_name="Жильё",
            title=name, amount=Decimal("100"), day_of_month=31,
        ))
    db.commit()
    due = date(2026, 2, 28)
    with SessionLocal() as concurrent:
        actor = concurrent.get(User, owner.id)
        pending = concurrent.query(RecurringExpense).all()
        assert apply_due_recurring_expenses(db, owner, due) == 2
        assert db.query(ExpenseCategory).count() == 1
        assert all(item.last_applied_month is None for item in pending)
        assert apply_due_recurring_expenses(concurrent, actor, due) == 0
    assert db.query(ExpenseItem).count() == 2
    assert apply_due_recurring_expenses(db, owner, date(2026, 3, 30)) == 0
    assert apply_due_recurring_expenses(db, owner, date(2026, 3, 31)) == 2
    assert db.query(ExpenseCategory).count() == 1
    assert db.query(ExpenseItem).count() == 4
