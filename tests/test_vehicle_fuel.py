from datetime import date
from decimal import Decimal

from app.services.vehicle_fuel import fuel_segments, fuel_summary


class Entry:
    def __init__(self, ident, odo, liters, cost, full):
        self.id, self.odometer, self.liters, self.total_cost, self.full_tank = ident, odo, Decimal(str(liters)), Decimal(str(cost)), full
        self.occurred_on = date(2026, 1, ident)


def test_full_to_full_includes_partials_and_excludes_start():
    entries = [Entry(1, 100000, 40, 2000, True), Entry(2, 100300, 20, 1000, False), Entry(3, 100650, 18, 900, False), Entry(4, 101000, 22, 1100, True)]
    segments = fuel_segments(entries)
    assert len(segments) == 1
    assert segments[0].distance_km == 1000 and segments[0].liters == Decimal("60") and segments[0].consumption == Decimal("6")
    assert fuel_summary(entries, segments)["cost_per_km"] == Decimal("3")


def test_first_full_is_only_baseline_and_invalid_distance_skips():
    assert not fuel_segments([Entry(1, 1, 10, 100, True)])
    assert not fuel_segments([Entry(1, 100, 10, 100, True), Entry(2, 100, 10, 100, True)])


def test_vehicle_fuel_keeps_milliliters_and_validates_amounts_and_dates(client, db, make_user, login):
    from app.models import Vehicle, VehicleFuelEntry

    owner = make_user("refueling")
    car = Vehicle(owner_id=owner.id, make="Ford", model="Focus", year=2020, current_odometer=500)
    db.add(car)
    db.commit()
    login(owner.username)
    url = f"/vehicles/{car.id}/fuel"
    fill = {"occurred_on": "2026-10-11", "odometer": "510", "liters": "17,355", "total_cost": "1041.30"}
    assert client.post(url, data=fill, follow_redirects=False).status_code == 303
    entry = db.query(VehicleFuelEntry).one()
    assert entry.liters == Decimal("17.355")
    assert entry.price_per_liter == Decimal("60.000")
    fill.update(liters="0.001", total_cost="0.06")
    assert client.post(f"{url}/{entry.id}/edit", data=fill, follow_redirects=False).status_code == 303
    db.refresh(entry)
    assert entry.liters == Decimal("0.001")
    for field in ("liters", "total_cost"):
        response = client.post(url, data={**fill, field: "1e9999999"}, follow_redirects=False)
        assert response.status_code == 200 and "alert error" in response.text
    assert db.query(VehicleFuelEntry).count() == 1
    assert client.get(url, params={"date_from": "not-a-date"}).status_code == 400
    response = client.get(url, params={"date_from": "2026-10-12", "date_to": "2026-10-10"})
    assert response.context["summary"]["liters"] == Decimal("0.001")
