import os
import stat
from decimal import Decimal

from buh_crm.core.disambiguation import (
    DisambiguationStore,
    check_duplicate_contact_requirement,
    format_person_label,
    normalize_name,
)
from buh_crm.core.models import AuditEntry, Client, Member, Transaction
from buh_crm.core.rbac import can_access_audit, can_modify_transaction
from buh_crm.reports.audit_writer import AuditFileWriter


def test_rbac_permissions():
    owner = Member(1, "Босс", "босс", "boss", "+998901111111", None, "owner", True, 1, "2026-12-02")
    m1 = Member(2, "Али", "али", "ali", None, None, "member", True, 1, "2026-12-02")
    m2 = Member(3, "Вали", "вали", "vali", None, None, "member", True, 1, "2026-12-02")
    tx_by_m1 = Transaction(
        1,
        "income",
        Decimal("100.00"),
        "USD",
        "карта",
        "прочее",
        None,
        None,
        None,
        "2026-12-02",
        "2026-12",
        2,
        "2026-12-02",
        "2026-12-02",
        False,
    )

    assert can_access_audit(owner) is True
    assert can_access_audit(m1) is False
    assert can_modify_transaction(owner, tx_by_m1) is True
    assert can_modify_transaction(m1, tx_by_m1) is True
    assert can_modify_transaction(m2, tx_by_m1) is False


def test_duplicate_name_requires_distinct_contact_and_formats_label():
    assert normalize_name("  Алишер   Каримов ") == "алишер каримов"
    existing = [Client(1, "Алишер", "алишер", None, "+998901112233", "alisher1", None, None, 1, "", "")]
    assert check_duplicate_contact_requirement(existing, phone=None, username=None) is not None
    assert check_duplicate_contact_requirement(existing, phone="+998901112233", username=None) is not None
    assert check_duplicate_contact_requirement(existing, phone="+998994445566", username=None) is None
    assert format_person_label("Алишер", "+998901112233", "alisher1", has_duplicate=True) == "Алишер (+998901112233, @alisher1)"
    assert format_person_label("Алишер", "+998901112233", "alisher1", has_duplicate=False) == "Алишер"

    store = DisambiguationStore(ttl_seconds=60)
    assert store.get(99) is None


def test_audit_writer_creates_monthly_md_and_csv_with_0700_dir(tmp_path):
    audit_dir = tmp_path / "audit"
    writer = AuditFileWriter(audit_dir)
    entry = AuditEntry(
        id=1,
        month="2026-12",
        user_id=2,
        user_name="Али (@ali)",
        event_type="blocked_offtopic",
        raw_message="как сделать яичницу",
        intent=None,
        action_summary="Отклонено по цензуре",
        before_json=None,
        after_json=None,
        created_at="2026-12-02T18:00:00+05:00",
    )
    md_path, csv_path = writer.append(entry)
    assert md_path.name == "2026-12_audit.md"
    assert csv_path.name == "2026-12_audit.csv"
    assert "как сделать яичницу" in md_path.read_text(encoding="utf-8")
    assert "blocked_offtopic" in csv_path.read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(audit_dir).st_mode) == 0o700


def test_only_allowed_company_creator_can_open_company(tmp_path, monkeypatch):
    import pytest

    from buh_crm.bot.app import BuhCRMApp
    from buh_crm.config import load_settings
    from buh_crm.core.rbac import PermissionErrorCRM, can_create_company
    from buh_crm.core.service import CRMService
    from buh_crm.db.repository import Repository
    from buh_crm.messaging.sms_provider import DisabledSmsProvider

    monkeypatch.setenv("ALLOWED_COMPANY_CREATOR_IDS", "100001")
    settings = load_settings(base_dir=tmp_path)
    assert settings.allowed_company_creator_ids == (100001,)
    assert can_create_company(100001, settings.allowed_company_creator_ids) is True
    assert can_create_company(999999, settings.allowed_company_creator_ids) is False

    repo = Repository(settings.db_path)
    audit = AuditFileWriter(settings.audit_dir)
    service = CRMService(
        repo,
        audit,
        DisambiguationStore(),
        allowed_company_creator_ids=settings.allowed_company_creator_ids,
    )
    app = BuhCRMApp(
        bot=None,  # type: ignore[arg-type]
        settings=settings,
        repo=repo,
        service=service,
        ai_provider=None,  # type: ignore[arg-type]
        sms_provider=DisabledSmsProvider(),
    )

    # Unauthorized user cannot open company via /start or service.register_owner
    denied_start = app.handle_start(user_id=999999, full_name="Чужой", username="intruder", text="/start Моя фирма")
    assert denied_start.ok is False
    assert repo.get_company() is None

    with pytest.raises(PermissionErrorCRM):
        service.register_owner(999999, "Чужой", "intruder", None, "Моя фирма")
    assert repo.get_company() is None
    md_files = list(settings.audit_dir.glob("*_audit.md"))
    assert "ACCESS_DENIED" in md_files[0].read_text(encoding="utf-8")

    # Allowed creator opens the company cleanly
    ok_start = app.handle_start(user_id=100001, full_name="Владелец", username="boss", text="/start Моя компания")
    assert ok_start.ok is True
    comp = repo.get_company()
    assert comp is not None
    assert comp.owner_id == 100001
    assert comp.name == "Моя компания"

    # After company exists, unauthorized user still gets access closed
    after_start = app.handle_start(user_id=999999, full_name="Чужой", username="intruder", text="/start")
    assert after_start.ok is False
    assert "Доступ закрыт" in after_start.text

