from decimal import Decimal

from buh_crm.db.repository import Repository


def test_company_member_client_and_deal_lifecycle(tmp_path):
    repo = Repository(tmp_path / "test.db")
    company = repo.create_company(
        name="Test LLC",
        owner_id=1,
        owner_name="Директор",
        owner_username="boss",
        owner_phone="+998901112233",
    )
    assert company.owner_id == 1
    owner = repo.get_member(1)
    assert owner is not None
    assert owner.role == "owner"

    client = repo.create_client(
        name="Алишер",
        created_by=1,
        phone="+998901234567",
        telegram_username="alisher",
    )
    deal = repo.create_deal(
        client_id=client.id,
        title="Сайт",
        total_amount=Decimal("1000.00"),
        currency="USD",
        reported_by=1,
        due_date="2026-12-10",
    )
    assert deal.status == "open"
    assert deal.paid_amount == Decimal("0.00")

    repo.create_transaction(
        kind="income",
        amount=Decimal("300.00"),
        currency="USD",
        source="карта",
        category="оплата заказа",
        created_by=1,
        client_id=client.id,
        deal_id=deal.id,
        tx_date="2026-12-02",
    )
    deal = repo.get_deal(deal.id)
    assert deal is not None
    assert deal.paid_amount == Decimal("300.00")
    assert deal.status == "partial"

    tx2 = repo.create_transaction(
        kind="income",
        amount=Decimal("700.00"),
        currency="USD",
        source="наличные",
        category="оплата заказа",
        created_by=1,
        client_id=client.id,
        deal_id=deal.id,
        tx_date="2026-12-03",
    )
    deal = repo.get_deal(deal.id)
    assert deal is not None
    assert deal.paid_amount == Decimal("1000.00")
    assert deal.status == "paid"
    assert deal.closed_at is not None

    # Soft delete reverts paid_amount and reopens deal
    repo.soft_delete_transaction(tx2.id)
    deal = repo.get_deal(deal.id)
    assert deal is not None
    assert deal.paid_amount == Decimal("300.00")
    assert deal.status == "partial"
    assert deal.closed_at is None


def test_reminder_log_idempotency(tmp_path):
    repo = Repository(tmp_path / "test.db")
    repo.create_company(name="Test", owner_id=1, owner_name="Owner")
    client = repo.create_client(name="Бекзод", created_by=1)
    deal = repo.create_deal(
        client_id=client.id,
        title="Аудит",
        total_amount=Decimal("500.00"),
        currency="USD",
        reported_by=1,
    )
    assert not repo.was_reminder_sent(deal.id, "2026-12-03", 1)
    repo.record_reminder_sent(deal.id, "2026-12-03", 1)
    assert repo.was_reminder_sent(deal.id, "2026-12-03", 1)
    # Second insert on same day does not crash
    repo.record_reminder_sent(deal.id, "2026-12-03", 1)
