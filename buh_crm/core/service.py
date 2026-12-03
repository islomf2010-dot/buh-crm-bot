from __future__ import annotations

import html
import json
import secrets
import string
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from buh_crm.core.disambiguation import (
    DisambiguationOption,
    DisambiguationStore,
    PendingDisambiguation,
    check_duplicate_contact_requirement,
    format_person_label,
    normalize_name,
)
from buh_crm.core.excel_importer import ExcelParseResult
from buh_crm.core.i18n import OFFTOPIC_REFUSAL_RU, t
from buh_crm.core.models import Client, Company, CompanyRequest, Deal, Member, Transaction, TxKind
from buh_crm.core.money import format_money, normalize_currency, normalize_phone, parse_decimal
from buh_crm.core.rbac import (
    PermissionErrorCRM,
    can_access_audit,
    can_modify_transaction,
    require_active_member,
    require_company_creator,
    require_owner,
)
from buh_crm.db.repository import Repository
from buh_crm.reports.audit_writer import AuditFileWriter

OFFTOPIC_REFUSAL_TEXT = OFFTOPIC_REFUSAL_RU


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return f"{obj:.2f}"
    return str(obj)


def _to_json(obj: Any) -> str:
    return json.dumps(asdict(obj), ensure_ascii=False, default=_json_default)


def _random_invite_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    token = "".join(secrets.choice(alphabet) for _ in range(6))
    return f"JOIN-{token}"


@dataclass
class ServiceResult:
    text: str
    client_card: Client | None = None
    member_card: Member | None = None
    deal: Deal | None = None
    disambiguation: PendingDisambiguation | None = None
    export_paths: list[Path] = field(default_factory=list)
    photo_paths: list[Path] = field(default_factory=list)
    ok: bool = True
    parse_mode: str | None = None
    reply_markup: Any | None = None


class CRMService:
    def __init__(
        self,
        repo: Repository,
        audit_writer: AuditFileWriter,
        disambiguation: DisambiguationStore,
        allowed_company_creator_ids: tuple[int, ...] = (),
    ) -> None:
        self.repo = repo
        self.audit_writer = audit_writer
        self.disambiguation = disambiguation
        self.allowed_company_creator_ids = tuple(allowed_company_creator_ids)

    def _is_uz(self, user_id: int) -> bool:
        m = self.repo.get_member(user_id)
        return m is not None and m.language == "uz"

    def _member_label(self, member: Member | None, user_id: int) -> str:
        if member is None:
            return f"User#{user_id}"
        parts: list[str] = []
        if member.phone:
            parts.append(member.phone)
        if member.username:
            parts.append(f"@{member.username}")
        return f"{member.full_name} ({', '.join(parts)})" if parts else member.full_name

    def _audit(
        self,
        *,
        user_id: int,
        event_type: str,
        raw_message: str,
        action_summary: str,
        intent: str | None = None,
        before_json: str | None = None,
        after_json: str | None = None,
        company_id: int | None = None,
    ) -> None:
        member = self.repo.get_member(user_id)
        cid = company_id if company_id is not None else (member.company_id if member else 1)
        entry = self.repo.add_audit_entry(
            user_id=user_id,
            user_name=self._member_label(member, user_id),
            event_type=event_type,
            raw_message=raw_message or action_summary,
            intent=intent,
            action_summary=action_summary,
            before_json=before_json,
            after_json=after_json,
            company_id=cid,
        )
        self.audit_writer.append(entry)

    def log_query(
        self,
        user_id: int,
        raw_message: str,
        intent: str | None,
        summary: str,
    ) -> None:
        self._audit(
            user_id=user_id,
            event_type="query",
            raw_message=raw_message,
            intent=intent,
            action_summary=summary,
        )

    def _user_company_id(self, user_id: int) -> int:
        m = self.repo.get_member(user_id)
        return m.company_id if m is not None else 1

    def is_super_admin(self, user_id: int) -> bool:
        return bool(self.allowed_company_creator_ids) and (user_id in self.allowed_company_creator_ids)

    def can_user_open_company(self, user_id: int) -> bool:
        if not self.allowed_company_creator_ids:
            return True
        return user_id in self.allowed_company_creator_ids or self.repo.has_company_permit(user_id)

    def _default_currency(self, company_id: int | None = None) -> str:
        company = self.repo.get_company(company_id=company_id)
        return company.default_currency if company else "UZS"

    def _company_now(self, company_id: int | None = None) -> datetime:
        company = self.repo.get_company(company_id=company_id)
        tz_name = company.timezone if company else "Asia/Tashkent"
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = timezone.utc
        return datetime.now(tz)

    def current_month(self, company_id: int | None = None) -> str:
        return self._company_now(company_id=company_id).strftime("%Y-%m")

    def current_date(self, company_id: int | None = None) -> str:
        return self._company_now(company_id=company_id).strftime("%Y-%m-%d")

    # ---- Company & Membership ----

    def register_owner(
        self,
        telegram_id: int,
        full_name: str,
        username: str | None,
        phone: str | None,
        company_name: str,
        default_currency: str = "UZS",
        *,
        bypass_creator_check: bool = False,
    ) -> Company:
        existing_member = self.repo.get_member(telegram_id)
        if existing_member is not None and existing_member.is_active:
            existing_comp = self.repo.get_company(existing_member.company_id)
            if existing_comp is not None:
                return existing_comp

        used_permit = False
        if not bypass_creator_check:
            if self.allowed_company_creator_ids and telegram_id not in self.allowed_company_creator_ids:
                if self.repo.has_company_permit(telegram_id):
                    used_permit = True
                else:
                    try:
                        require_company_creator(telegram_id, self.allowed_company_creator_ids)
                    except PermissionErrorCRM:
                        self._audit(
                            user_id=telegram_id,
                            event_type="access_denied",
                            raw_message=f"/start {company_name}",
                            intent="register_owner",
                            action_summary=f"Попытка открыть компанию без разрешения (user_id={telegram_id}, name={full_name})",
                            company_id=1,
                        )
                        raise

        company = self.repo.create_company(
            name=company_name,
            owner_id=telegram_id,
            owner_name=full_name,
            owner_username=username,
            owner_phone=phone,
            default_currency=normalize_currency(default_currency, default="UZS"),
        )
        if used_permit:
            self.repo.revoke_company_permit(telegram_id)
        self._audit(
            user_id=telegram_id,
            event_type="member_change",
            raw_message=f"/start {company_name}",
            intent="register_owner",
            action_summary=f"Создана компания #{company.id} «{company.name}», владелец {full_name}",
            after_json=_to_json(company),
            company_id=company.id,
        )
        return company

    # ---- Super-Admin Company Approval & Permits ----

    def request_company_creation(
        self,
        *,
        user_id: int,
        full_name: str,
        username: str | None,
        company_name: str,
    ) -> tuple[ServiceResult, CompanyRequest | None]:
        existing_member = self.repo.get_member(user_id)
        if existing_member is not None and existing_member.is_active:
            comp = self.repo.get_company(existing_member.company_id)
            c_name = comp.name if comp else f"#{existing_member.company_id}"
            return ServiceResult(text=f"ℹ️ Вы уже состоите в компании «{c_name}».", ok=False), None

        cleaned_name = company_name.strip()
        if len(cleaned_name) < 2:
            return ServiceResult(text="❌ Укажите название компании (минимум 2 символа).", ok=False), None

        pending = self.repo.get_pending_company_request_for_user(user_id)
        if pending is not None:
            return (
                ServiceResult(
                    text=(
                        f"⏳ Ваша заявка #{pending.id} на открытие компании «{pending.company_name}» "
                        "уже отправлена администратору и ожидает одобрения."
                    ),
                    ok=False,
                ),
                None,
            )

        req = self.repo.create_company_request(
            requester_id=user_id,
            requester_name=full_name,
            requester_username=username,
            company_name=cleaned_name,
        )
        self._audit(
            user_id=user_id,
            event_type="member_change",
            raw_message=f"[request_company] {cleaned_name}",
            intent="request_company",
            action_summary=f"Заявка #{req.id} на открытие компании «{req.company_name}» от {full_name} (id:{user_id})",
            company_id=1,
        )
        return (
            ServiceResult(
                text=(
                    f"📨 <b>Заявка #{req.id} отправлена администратору!</b>\n"
                    f"Компания: <b>{html.escape(req.company_name)}</b>\n\n"
                    "Как только администратор даст разрешение, вы сразу получите уведомление здесь."
                ),
                ok=True,
                parse_mode="HTML",
            ),
            req,
        )

    def approve_company_request(
        self,
        *,
        admin_id: int,
        request_id: int,
    ) -> tuple[ServiceResult, Company | None, CompanyRequest | None]:
        if not self.is_super_admin(admin_id):
            return ServiceResult(text="⛔ Одобрять открытие компаний может только администратор бота.", ok=False), None, None

        req = self.repo.get_company_request(request_id)
        if req is None:
            return ServiceResult(text=f"❌ Заявка #{request_id} не найдена.", ok=False), None, None
        if req.status != "pending":
            return ServiceResult(text=f"ℹ️ Заявка #{request_id} уже обработана ({req.status}).", ok=False), None, req

        existing_member = self.repo.get_member(req.requester_id)
        if existing_member is not None and existing_member.is_active:
            resolved = self.repo.resolve_company_request(
                req.id, status="rejected", reviewed_by=admin_id
            )
            return (
                ServiceResult(
                    text=f"ℹ️ Пользователь {req.requester_name} уже состоит в активной компании.",
                    ok=False,
                ),
                None,
                resolved,
            )

        company = self.register_owner(
            telegram_id=req.requester_id,
            full_name=req.requester_name,
            username=req.requester_username,
            phone=None,
            company_name=req.company_name,
            bypass_creator_check=True,
        )
        resolved = self.repo.resolve_company_request(
            req.id,
            status="approved",
            reviewed_by=admin_id,
            company_id=company.id,
        )
        self._audit(
            user_id=admin_id,
            event_type="member_change",
            raw_message=f"[approve_company] #{req.id}",
            intent="approve_company",
            action_summary=f"Администратор одобрил заявку #{req.id}: открыта компания #{company.id} «{company.name}» для {req.requester_name} (id:{req.requester_id})",
            company_id=1,
        )
        return (
            ServiceResult(
                text=(
                    f"✅ <b>Заявка #{req.id} одобрена!</b>\n"
                    f"Открыта отдельная компания <b>#{company.id} «{html.escape(company.name)}»</b>\n"
                    f"Владелец: {html.escape(req.requester_name)} (<code>{req.requester_id}</code>)."
                ),
                ok=True,
                parse_mode="HTML",
            ),
            company,
            resolved,
        )

    def reject_company_request(
        self,
        *,
        admin_id: int,
        request_id: int,
    ) -> tuple[ServiceResult, CompanyRequest | None]:
        if not self.is_super_admin(admin_id):
            return ServiceResult(text="⛔ Отклонять заявки может только администратор бота.", ok=False), None

        req = self.repo.get_company_request(request_id)
        if req is None:
            return ServiceResult(text=f"❌ Заявка #{request_id} не найдена.", ok=False), None
        if req.status != "pending":
            return ServiceResult(text=f"ℹ️ Заявка #{request_id} уже обработана ({req.status}).", ok=False), req

        resolved = self.repo.resolve_company_request(req.id, status="rejected", reviewed_by=admin_id)
        self._audit(
            user_id=admin_id,
            event_type="member_change",
            raw_message=f"[reject_company] #{req.id}",
            intent="reject_company",
            action_summary=f"Администратор отклонил заявку #{req.id} на открытие компании «{req.company_name}» от {req.requester_name} (id:{req.requester_id})",
            company_id=1,
        )
        return (
            ServiceResult(
                text=f"❌ Заявка #{req.id} («{html.escape(req.company_name)}» от {html.escape(req.requester_name)}) отклонена.",
                ok=True,
                parse_mode="HTML",
            ),
            resolved,
        )

    def grant_company_permit(self, *, admin_id: int, target_user_id: int) -> ServiceResult:
        if not self.is_super_admin(admin_id):
            return ServiceResult(text="⛔ Выдавать разрешение на открытие компании может только администратор бота.", ok=False)
        self.repo.grant_company_permit(target_user_id, granted_by=admin_id)
        self._audit(
            user_id=admin_id,
            event_type="member_change",
            raw_message=f"/allow_company {target_user_id}",
            intent="grant_company_permit",
            action_summary=f"Выдано одноразовое разрешение открыть компанию для Telegram ID {target_user_id}",
            company_id=1,
        )
        return ServiceResult(
            text=(
                f"✅ Разрешение выдано пользователю <code>{target_user_id}</code>.\n"
                "Теперь он может открыть свою компанию командой:\n"
                "<code>/start Название компании</code>"
            ),
            ok=True,
            parse_mode="HTML",
        )

    def revoke_company_permit(self, *, admin_id: int, target_user_id: int) -> ServiceResult:
        if not self.is_super_admin(admin_id):
            return ServiceResult(text="⛔ Отзывать разрешение может только администратор бота.", ok=False)
        removed = self.repo.revoke_company_permit(target_user_id)
        if not removed:
            return ServiceResult(text=f"ℹ️ У пользователя {target_user_id} нет активного разрешения.", ok=False)
        self._audit(
            user_id=admin_id,
            event_type="member_change",
            raw_message=f"/revoke_company {target_user_id}",
            intent="revoke_company_permit",
            action_summary=f"Отозвано разрешение открыть компанию для Telegram ID {target_user_id}",
            company_id=1,
        )
        return ServiceResult(text=f"🗑 Разрешение для пользователя <code>{target_user_id}</code> отозвано.", ok=True, parse_mode="HTML")

    def create_invite(
        self,
        owner_id: int,
        full_name: str | None = None,
        phone: str | None = None,
        position: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(owner_id)
        try:
            active_owner = require_owner(member)
        except PermissionErrorCRM as exc:
            self._audit(
                user_id=owner_id,
                event_type="access_denied",
                raw_message=raw_message or "/invite",
                intent="manage_member",
                action_summary="Попытка создать инвайт без прав владельца",
            )
            return ServiceResult(text=str(exc), ok=False)

        cid = active_owner.company_id
        code = _random_invite_code()
        expires = (self._company_now(company_id=cid) + timedelta(hours=72)).isoformat(timespec="seconds")
        invite = self.repo.create_invite(
            code=code,
            created_by=owner_id,
            expires_at=expires,
            full_name=full_name,
            phone=phone,
            position=position,
            company_id=cid,
        )
        self._audit(
            user_id=owner_id,
            event_type="member_change",
            raw_message=raw_message or f"/invite {full_name or ''}".strip(),
            intent="manage_member",
            action_summary=f"Создан одноразовый инвайт-код {invite.code} (для: {full_name or 'участника'})",
            after_json=_to_json(invite),
        )
        is_uz = self._is_uz(owner_id)
        if is_uz:
            text = (
                f"🎟 Bir martalik taklif kodi yaratildi: `{invite.code}`\n"
                f"Uni xodimga yuboring — botga quyidagi buyruqni yozsin:\n"
                f"`/join {invite.code}` (72 soat amal qiladi)."
            )
        else:
            text = (
                f"🎟 Одноразовый код приглашения создан: `{invite.code}`\n"
                f"Передайте его сотруднику — пусть отправит боту команду:\n"
                f"`/join {invite.code}` (действует 72 часа)."
            )
        return ServiceResult(text=text, ok=True)

    def join_by_invite(
        self,
        telegram_id: int,
        full_name: str,
        username: str | None,
        phone: str | None,
        code: str,
    ) -> ServiceResult:
        existing_self = self.repo.get_member(telegram_id)
        if existing_self and existing_self.is_active:
            return ServiceResult(text="✅ Вы уже состоите в компании.", member_card=existing_self, ok=True)

        invite = self.repo.get_invite(code)
        if invite is None:
            return ServiceResult(text="❌ Инвайт-код не найден.", ok=False)
        if invite.used_by is not None:
            return ServiceResult(text="❌ Этот инвайт-код уже использован.", ok=False)

        try:
            expires_dt = datetime.fromisoformat(invite.expires_at)
            if self._company_now(company_id=invite.company_id) > expires_dt:
                return ServiceResult(text="❌ Срок действия инвайт-кода истёк. Запросите новый у владельца.", ok=False)
        except ValueError:
            pass

        chosen_name = (invite.full_name or full_name).strip()
        chosen_phone = normalize_phone(phone or invite.phone)
        norm = normalize_name(chosen_name)
        same_name_members = [
            m for m in self.repo.find_members_by_normalized_name(norm, active_only=True, company_id=invite.company_id)
            if m.telegram_id != telegram_id
        ]
        dup_err = check_duplicate_contact_requirement(same_name_members, chosen_phone, username)
        if dup_err is not None:
            return ServiceResult(
                text=f"⚠️ {dup_err}\nОтправьте команду с телефоном: `/join {invite.code} +998901234567`",
                ok=False,
            )

        member = self.repo.upsert_member(
            telegram_id=telegram_id,
            full_name=chosen_name,
            username=username,
            phone=chosen_phone,
            position=invite.position,
            role="member",
            added_by=invite.created_by,
            is_active=True,
            company_id=invite.company_id,
        )
        self.repo.mark_invite_used(invite.code, telegram_id)
        self._audit(
            user_id=telegram_id,
            event_type="member_change",
            raw_message=f"/join {invite.code}",
            intent="manage_member",
            action_summary=f"Участник {self._member_label(member, telegram_id)} присоединился по коду {invite.code}",
            after_json=_to_json(member),
        )
        return ServiceResult(
            text=f"✅ Добро пожаловать в компанию, {member.full_name}! Ваша карточка участника создана.",
            member_card=member,
            ok=True,
        )

    def remove_member(self, owner_id: int, target_member_id: int, raw_message: str = "") -> ServiceResult:
        actor = self.repo.get_member(owner_id)
        try:
            require_owner(actor)
        except PermissionErrorCRM as exc:
            self._audit(
                user_id=owner_id,
                event_type="access_denied",
                raw_message=raw_message,
                intent="manage_member",
                action_summary=f"Попытка удалить участника {target_member_id} без прав владельца",
            )
            return ServiceResult(text=str(exc), ok=False)

        if target_member_id == owner_id:
            return ServiceResult(text="❌ Владелец не может удалить сам себя.", ok=False)
        assert actor is not None
        target = self.repo.get_member(target_member_id, company_id=actor.company_id)
        if target is None or not target.is_active:
            return ServiceResult(text="❌ Активный участник не найден.", ok=False)

        deactivated = self.repo.deactivate_member(target_member_id)
        self._audit(
            user_id=owner_id,
            event_type="member_change",
            raw_message=raw_message,
            intent="manage_member",
            action_summary=f"Удалён участник {target.full_name} (id:{target_member_id})",
            before_json=_to_json(target),
            after_json=_to_json(deactivated) if deactivated else None,
        )
        is_uz = self._is_uz(owner_id)
        return ServiceResult(
            text=(
                f"🗑 Xodim {target.full_name} kompaniyadan o'chirildi."
                if is_uz
                else f"🗑 Участник {target.full_name} отключён от компании."
            ),
            ok=True,
        )

    def update_company_settings(
        self,
        owner_id: int,
        *,
        name: str | None = None,
        default_currency: str | None = None,
        reminder_time: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        actor = self.repo.get_member(owner_id)
        try:
            require_owner(actor)
        except PermissionErrorCRM as exc:
            self._audit(
                user_id=owner_id,
                event_type="access_denied",
                raw_message=raw_message,
                intent="update_company_settings",
                action_summary="Попытка изменить настройки компании без прав владельца",
            )
            return ServiceResult(text=str(exc), ok=False)

        assert actor is not None
        cid = actor.company_id
        before = self.repo.get_company(company_id=cid)
        norm_curr = normalize_currency(default_currency, default=self._default_currency(company_id=cid)) if default_currency else None
        updated = self.repo.update_company(
            company_id=cid,
            name=name,
            default_currency=norm_curr,
            reminder_time=reminder_time,
        )
        self._audit(
            user_id=owner_id,
            event_type="update",
            raw_message=raw_message,
            intent="update_company_settings",
            action_summary=f"Обновлены настройки компании: {updated.name}, валюта {updated.default_currency}, напоминания {updated.reminder_time}",
            before_json=_to_json(before) if before else None,
            after_json=_to_json(updated),
        )
        is_uz = self._is_uz(owner_id)
        if is_uz:
            text = (
                f"✅ Kompaniya sozlamalari yangilandi:\n"
                f"• Nomi: {updated.name}\n"
                f"• Asosiy valyuta: {updated.default_currency}\n"
                f"• Qarz eslatmalari vaqti: {updated.reminder_time} ({updated.timezone})"
            )
        else:
            text = (
                f"✅ Настройки компании обновлены:\n"
                f"• Название: {updated.name}\n"
                f"• Валюта по умолчанию: {updated.default_currency}\n"
                f"• Время напоминаний о долгах: {updated.reminder_time} ({updated.timezone})"
            )
        return ServiceResult(text=text, ok=True)

    # ---- Censorship / Off-topic ----

    def record_blocked_offtopic(self, user_id: int, raw_message: str) -> ServiceResult:
        member = self.repo.get_member(user_id)
        lang = member.language if member else "ru"
        self._audit(
            user_id=user_id,
            event_type="blocked_offtopic",
            raw_message=raw_message,
            intent=None,
            action_summary="Запрос отклонён цензурой (вне темы бухгалтерии/CRM)",
        )
        return ServiceResult(text=t("offtopic_refusal", lang), ok=False)

    # ---- Audit Files (Owner-only) ----

    def get_audit_files(self, user_id: int, month: str | None = None, raw_message: str = "") -> ServiceResult:
        member = self.repo.get_member(user_id)
        cid = member.company_id if member else 1
        target_month = month or self.current_month(company_id=cid)
        is_uz = self._is_uz(user_id)
        if not can_access_audit(member):
            self._audit(
                user_id=user_id,
                event_type="access_denied",
                raw_message=raw_message or f"/audit {target_month}",
                intent="audit_report",
                action_summary=f"Отказ в доступе к аудит-файлу за {target_month} (не владелец)",
            )
            return ServiceResult(
                text=(
                    "⛔ O'zgarishlar va savollar audit jurnali faqat kompaniya egasi uchun ochiq."
                    if is_uz
                    else "⛔ Журнал изменений и запросов доступен строго только владельцу компании."
                ),
                ok=False,
            )

        md_path, csv_path = self.audit_writer.get_month_files(target_month, company_id=cid)
        existing = [p for p in (md_path, csv_path) if p.exists()]
        self._audit(
            user_id=user_id,
            event_type="export",
            raw_message=raw_message or f"/audit {target_month}",
            intent="audit_report",
            action_summary=f"Владелец запросил закрытый аудит за {target_month}",
        )
        existing = [p for p in (md_path, csv_path) if p.exists()]
        if not existing:
            return ServiceResult(
                text=(
                    f"📂 {target_month} oyi uchun audit jurnalida hali yozuvlar yo'q."
                    if is_uz
                    else f"📂 За {target_month} записей в журнале аудита пока нет."
                ),
                ok=True,
            )
        return ServiceResult(
            text=(
                f"🔒 {target_month} oyi uchun yopiq audit va o'zgarishlar jurnali:"
                if is_uz
                else f"🔒 Закрытый журнал аудита и изменений за {target_month}:"
            ),
            export_paths=existing,
            ok=True,
        )

    # ---- Clients & Same-Name Resolution ----

    def _find_client_matches(
        self,
        *,
        client_id: int | None = None,
        client_name: str | None = None,
        client_phone: str | None = None,
        client_username: str | None = None,
        company_id: int | None = None,
    ) -> list[Client]:
        if client_id is not None:
            found = self.repo.get_client(client_id, company_id=company_id)
            return [found] if found else []

        norm_phone = normalize_phone(client_phone)
        clean_user = client_username.strip().lstrip("@").lower() if client_username else None

        candidates = (
            self.repo.find_clients_by_normalized_name(normalize_name(client_name), company_id=company_id)
            if client_name
            else []
        )
        if not candidates and client_name:
            candidates = self.repo.search_clients(client_name, company_id=company_id)

        if candidates and (norm_phone or clean_user):
            filtered = [
                c
                for c in candidates
                if (norm_phone and c.phone == norm_phone)
                or (clean_user and (c.telegram_username or "").lower() == clean_user)
            ]
            return filtered
        return candidates

    def _build_client_disambiguation(
        self,
        user_id: int,
        action: str,
        payload: dict[str, Any],
        matches: list[Client],
        raw_message: str,
    ) -> ServiceResult:
        options: list[DisambiguationOption] = []
        is_uz = self._is_uz(user_id)
        header = (
            "🔎 Bir xil ismli bir nechta mijoz topildi. Keraklisini tanlang (tugmani bosing yoki raqamini yozing):"
            if is_uz
            else "🔎 Найдено несколько клиентов с одинаковым именем. Выберите нужного (нажмите кнопку или отправьте номер):"
        )
        lines = [header]
        for idx, c in enumerate(matches, start=1):
            label = format_person_label(c.name, c.phone, c.telegram_username, has_duplicate=True)
            if c.company_name:
                label = f"{label} — {c.company_name}"
            options.append(DisambiguationOption(entity_id=c.id, label=label))
            lines.append(f"{idx}) {label}")

        pending = PendingDisambiguation(
            user_id=user_id,
            entity_kind="client",
            action=action,
            payload=payload,
            options=options,
            raw_message=raw_message,
        )
        self.disambiguation.put(pending)
        return ServiceResult(text="\n".join(lines), disambiguation=pending, ok=True)

    def upsert_client(
        self,
        user_id: int,
        *,
        name: str,
        client_id: int | None = None,
        company_name: str | None = None,
        phone: str | None = None,
        telegram_username: str | None = None,
        whatsapp_phone: str | None = None,
        notes: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        cid = active.company_id
        if client_id is not None:
            before = self.repo.get_client(client_id, company_id=cid)
            if before is None:
                return ServiceResult(text=f"❌ Клиент #{client_id} не найден.", ok=False)
            updated = self.repo.update_client(
                client_id,
                name=name,
                company_name=company_name,
                phone=phone,
                telegram_username=telegram_username,
                whatsapp_phone=whatsapp_phone,
                notes=notes,
            )
            self._audit(
                user_id=user_id,
                event_type="update",
                raw_message=raw_message,
                intent="upsert_client",
                action_summary=f"Обновлена карточка клиента #{updated.id} ({updated.name})",
                before_json=_to_json(before),
                after_json=_to_json(updated),
            )
            is_uz = self._is_uz(user_id)
            return ServiceResult(
                text=(
                    f"✅ «{updated.name}» mijoz kartochkasi yangilandi."
                    if is_uz
                    else f"✅ Карточка клиента «{updated.name}» обновлена."
                ),
                client_card=updated,
                ok=True,
            )

        existing = self.repo.find_clients_by_normalized_name(normalize_name(name), company_id=cid)
        dup_err = check_duplicate_contact_requirement(existing, phone, telegram_username)
        if dup_err is not None:
            return ServiceResult(text=f"⚠️ {dup_err}", ok=False)

        created = self.repo.create_client(
            name=name,
            created_by=user_id,
            company_name=company_name,
            phone=phone,
            telegram_username=telegram_username,
            whatsapp_phone=whatsapp_phone,
            notes=notes,
            company_id=cid,
        )
        self._audit(
            user_id=user_id,
            event_type="create",
            raw_message=raw_message,
            intent="upsert_client",
            action_summary=f"Создана карточка клиента #{created.id} ({created.name})",
            after_json=_to_json(created),
        )
        is_uz = self._is_uz(user_id)
        return ServiceResult(
            text=(
                f"✅ «{created.name}» mijozi bazaga qo'shildi."
                if is_uz
                else f"✅ Клиент «{created.name}» добавлен в базу."
            ),
            client_card=created,
            ok=True,
        )

    # ---- Transactions ----

    def record_transaction(
        self,
        user_id: int,
        *,
        kind: TxKind,
        amount: str | int | Decimal,
        currency: str | None = None,
        source: str = "наличные",
        category: str = "прочее",
        client_id: int | None = None,
        client_name: str | None = None,
        client_phone: str | None = None,
        client_username: str | None = None,
        deal_id: int | None = None,
        comment: str | None = None,
        tx_date: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        cid = active.company_id
        try:
            dec_amount = parse_decimal(amount)
        except ValueError as exc:
            return ServiceResult(text=f"❌ {exc}", ok=False)

        curr = normalize_currency(currency, default=self._default_currency(company_id=cid))
        if deal_id is not None:
            linked_deal = self.repo.get_deal(deal_id, company_id=cid)
            if linked_deal is None:
                return ServiceResult(text=f"❌ Заказ #{deal_id} не найден.", ok=False)
            if linked_deal.status in ("paid", "cancelled"):
                return ServiceResult(text=f"ℹ️ Заказ #{deal_id} уже закрыт ({linked_deal.status}).", ok=False)
            if kind == "income":
                if curr != linked_deal.currency:
                    return ServiceResult(
                        text=f"⚠️ Валюта ({curr}) не совпадает с валютой заказа #{deal_id} ({linked_deal.currency}).",
                        ok=False,
                    )
                if dec_amount > linked_deal.remaining_amount:
                    return ServiceResult(
                        text=(
                            f"⚠️ Переплата по заказу #{deal_id}: остаток долга "
                            f"{format_money(linked_deal.remaining_amount, linked_deal.currency)}, "
                            f"а указано {format_money(dec_amount, curr)}. Операция не записана."
                        ),
                        ok=False,
                    )

        resolved_client: Client | None = None

        if client_id is not None or client_name:
            matches = self._find_client_matches(
                client_id=client_id,
                client_name=client_name,
                client_phone=client_phone,
                client_username=client_username,
                company_id=cid,
            )
            if len(matches) > 1:
                return self._build_client_disambiguation(
                    user_id=user_id,
                    action="record_transaction",
                    payload={
                        "kind": kind,
                        "amount": f"{dec_amount:.2f}",
                        "currency": curr,
                        "source": source,
                        "category": category,
                        "deal_id": deal_id,
                        "comment": comment,
                        "tx_date": tx_date,
                    },
                    matches=matches,
                    raw_message=raw_message,
                )
            elif len(matches) == 1:
                resolved_client = matches[0]
            elif client_name:
                resolved_client = self.repo.create_client(
                    name=client_name,
                    created_by=user_id,
                    phone=client_phone,
                    telegram_username=client_username,
                    company_id=cid,
                )

        tx = self.repo.create_transaction(
            kind=kind,
            amount=dec_amount,
            currency=curr,
            source=source or "наличные",
            category=category or "прочее",
            created_by=user_id,
            client_id=resolved_client.id if resolved_client else None,
            deal_id=deal_id,
            comment=comment,
            tx_date=tx_date or self.current_date(company_id=cid),
            company_id=cid,
        )
        is_uz = self._is_uz(user_id)
        kind_ru = "Приход" if kind == "income" else "Расход"
        client_part = f" | Клиент: {resolved_client.name}" if resolved_client else ""
        summary = f"{kind_ru} #{tx.id}: {format_money(tx.amount, tx.currency)} ({tx.source}, {tx.category}){client_part}"
        self._audit(
            user_id=user_id,
            event_type="create",
            raw_message=raw_message,
            intent="record_transaction",
            action_summary=summary,
            after_json=_to_json(tx),
        )
        if is_uz:
            kind_uz = "Kirim" if kind == "income" else "Chiqim"
            c_part_uz = f" | Mijoz: {resolved_client.name}" if resolved_client else ""
            reply_text = f"✅ Yozib qo'yildi — {kind_uz} #{tx.id}: {format_money(tx.amount, tx.currency)} ({tx.source}, {tx.category}){c_part_uz}"
        else:
            reply_text = f"✅ Записано — {summary}"
        return ServiceResult(
            text=reply_text,
            client_card=resolved_client,
            ok=True,
        )

    # ---- Deals & Partial Payments ----

    def create_deal(
        self,
        user_id: int,
        *,
        title: str,
        total_amount: str | int | Decimal,
        currency: str | None = None,
        client_id: int | None = None,
        client_name: str | None = None,
        client_phone: str | None = None,
        client_username: str | None = None,
        initial_payment: str | int | Decimal | None = None,
        source: str = "наличные",
        due_date: str | None = None,
        notes: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        cid = active.company_id
        try:
            dec_total = parse_decimal(total_amount)
            dec_init = parse_decimal(initial_payment, allow_zero=True) if initial_payment is not None else Decimal("0.00")
        except ValueError as exc:
            return ServiceResult(text=f"❌ {exc}", ok=False)

        if dec_init > dec_total:
            return ServiceResult(
                text=(
                    f"⚠️ Первичная оплата ({dec_init:.2f}) больше суммы заказа ({dec_total:.2f}). "
                    "Уточните сумму заказа и размер оплаты."
                ),
                ok=False,
            )

        curr = normalize_currency(currency, default=self._default_currency(company_id=cid))

        if client_id is None and not client_name:
            return ServiceResult(text="❓ Укажите имя клиента для создания заказа.", ok=False)

        matches = self._find_client_matches(
            client_id=client_id,
            client_name=client_name,
            client_phone=client_phone,
            client_username=client_username,
            company_id=cid,
        )
        if len(matches) > 1:
            return self._build_client_disambiguation(
                user_id=user_id,
                action="create_deal",
                payload={
                    "title": title,
                    "total_amount": f"{dec_total:.2f}",
                    "currency": curr,
                    "initial_payment": f"{dec_init:.2f}" if dec_init > 0 else None,
                    "source": source,
                    "due_date": due_date,
                    "notes": notes,
                },
                matches=matches,
                raw_message=raw_message,
            )
        if len(matches) == 1:
            client = matches[0]
        else:
            assert client_name is not None
            client = self.repo.create_client(
                name=client_name,
                created_by=user_id,
                phone=client_phone,
                telegram_username=client_username,
                company_id=cid,
            )

        deal = self.repo.create_deal_with_initial_payment(
            client_id=client.id,
            title=title,
            total_amount=dec_total,
            currency=curr,
            reported_by=user_id,
            initial_payment=dec_init,
            source=source or "наличные",
            due_date=due_date,
            notes=notes,
            tx_date=self.current_date(company_id=cid),
            company_id=cid,
        )

        is_uz = self._is_uz(user_id)
        summary = (
            f"Заказ #{deal.id} «{deal.title}» для {client.name}: "
            f"сумма {format_money(deal.total_amount, deal.currency)}, "
            f"оплачено {format_money(deal.paid_amount, deal.currency)}, "
            f"остаток долга {format_money(deal.remaining_amount, deal.currency)}"
        )
        self._audit(
            user_id=user_id,
            event_type="create",
            raw_message=raw_message,
            intent="create_deal",
            action_summary=summary,
            after_json=_to_json(deal),
        )
        if is_uz:
            rem_note = (
                "\n⏰ Qarz to'liq yopilguncha sizga har kuni eslatma yuborib turaman."
                if deal.remaining_amount > 0
                else "\n✅ Buyurtma to'liq to'landi."
            )
            reply_text = (
                f"✅ Buyurtma #{deal.id} «{deal.title}» ({client.name}) rasmiylashtirildi:\n"
                f"jami {format_money(deal.total_amount, deal.currency)}, "
                f"to'langan {format_money(deal.paid_amount, deal.currency)}, "
                f"qarz qoldig'i {format_money(deal.remaining_amount, deal.currency)}{rem_note}"
            )
        else:
            reminder_note = (
                "\n⏰ Пока долг не погашен, я буду присылать вам ежедневное напоминание."
                if deal.remaining_amount > 0
                else "\n✅ Заказ полностью оплачен."
            )
            reply_text = f"✅ Оформлен {summary}{reminder_note}"
        return ServiceResult(
            text=reply_text,
            client_card=client,
            deal=deal,
            ok=True,
        )

    def record_deal_payment(
        self,
        user_id: int,
        *,
        amount: str | int | Decimal,
        currency: str | None = None,
        source: str = "наличные",
        deal_id: int | None = None,
        client_id: int | None = None,
        client_name: str | None = None,
        client_phone: str | None = None,
        client_username: str | None = None,
        comment: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        cid = active.company_id
        try:
            dec_amount = parse_decimal(amount)
        except ValueError as exc:
            return ServiceResult(text=f"❌ {exc}", ok=False)

        deal: Deal | None = None
        client: Client | None = None

        if deal_id is not None:
            deal = self.repo.get_deal(deal_id, company_id=cid)
            if deal is None:
                return ServiceResult(text=f"❌ Заказ #{deal_id} не найден.", ok=False)
            client = self.repo.get_client(deal.client_id, company_id=cid)
        else:
            matches = self._find_client_matches(
                client_id=client_id,
                client_name=client_name,
                client_phone=client_phone,
                client_username=client_username,
                company_id=cid,
            )
            if len(matches) > 1:
                return self._build_client_disambiguation(
                    user_id=user_id,
                    action="record_deal_payment",
                    payload={
                        "amount": f"{dec_amount:.2f}",
                        "currency": currency,
                        "source": source,
                        "comment": comment,
                    },
                    matches=matches,
                    raw_message=raw_message,
                )
            if not matches:
                return ServiceResult(text="❌ Клиент с открытым долгом не найден.", ok=False)
            client = matches[0]
            open_deals = self.repo.list_deals(client_id=client.id, only_open=True, company_id=cid)
            if not open_deals:
                return ServiceResult(
                    text=f"ℹ️ У клиента {client.name} нет открытых долгов. Записать это как обычный приход?",
                    client_card=client,
                    ok=False,
                )
            if len(open_deals) > 1:
                options = [
                    DisambiguationOption(
                        entity_id=d.id,
                        label=f"Заказ #{d.id} «{d.title}» — остаток {format_money(d.remaining_amount, d.currency)}",
                    )
                    for d in open_deals
                ]
                lines = [f"🔎 У клиента {client.name} несколько открытых заказов. Выберите заказ для оплаты:"]
                for idx, opt in enumerate(options, start=1):
                    lines.append(f"{idx}) {opt.label}")
                pending = PendingDisambiguation(
                    user_id=user_id,
                    entity_kind="deal",
                    action="record_deal_payment",
                    payload={
                        "amount": f"{dec_amount:.2f}",
                        "currency": currency,
                        "source": source,
                        "comment": comment,
                    },
                    options=options,
                    raw_message=raw_message,
                )
                self.disambiguation.put(pending)
                return ServiceResult(text="\n".join(lines), disambiguation=pending, ok=True)
            deal = open_deals[0]

        if deal.status in ("paid", "cancelled"):
            return ServiceResult(text=f"ℹ️ Заказ #{deal.id} «{deal.title}» уже закрыт ({deal.status}).", ok=False)

        pay_currency = normalize_currency(currency, default=deal.currency) if currency else deal.currency
        if pay_currency != deal.currency:
            return ServiceResult(
                text=(
                    f"⚠️ Валюта оплаты ({pay_currency}) не совпадает с валютой заказа #{deal.id} ({deal.currency}). "
                    "Укажите оплату в валюте заказа или запишите отдельной операцией."
                ),
                ok=False,
            )

        remaining = deal.remaining_amount
        if dec_amount > remaining:
            return ServiceResult(
                text=(
                    f"⚠️ Переплата по заказу #{deal.id} «{deal.title}»!\n"
                    f"Остаток долга: {format_money(remaining, deal.currency)}, "
                    f"а вы указали оплату {format_money(dec_amount, deal.currency)}.\n"
                    "Операция НЕ записана, чтобы не испортить баланс. Уточните сумму оплаты или запишите разницу как новый заказ/аванс."
                ),
                client_card=client,
                deal=deal,
                ok=False,
            )

        before_deal = deal
        self.repo.create_transaction(
            kind="income",
            amount=dec_amount,
            currency=deal.currency,
            source=source or "наличные",
            category="оплата заказа",
            created_by=user_id,
            client_id=deal.client_id,
            deal_id=deal.id,
            comment=comment or f"Доплата по заказу #{deal.id}: {deal.title}",
            tx_date=self.current_date(),
        )
        is_uz = self._is_uz(user_id)
        updated_deal = self.repo.get_deal(deal.id) or deal
        client_label = client.name if client else f"Клиент#{deal.client_id}"
        status_note = (
            "🎉 Долг полностью погашен! Напоминания по заказу отключены."
            if updated_deal.status == "paid"
            else f"Остаток долга: {format_money(updated_deal.remaining_amount, updated_deal.currency)}."
        )
        summary = (
            f"Доплата по заказу #{updated_deal.id} ({client_label}): "
            f"+{format_money(dec_amount, updated_deal.currency)} ({source}). {status_note}"
        )
        self._audit(
            user_id=user_id,
            event_type="update",
            raw_message=raw_message,
            intent="record_deal_payment",
            action_summary=summary,
            before_json=_to_json(before_deal),
            after_json=_to_json(updated_deal),
        )
        if is_uz:
            st_uz = (
                "🎉 Qarz to'liq yopildi! Eslatmalar to'xtatildi."
                if updated_deal.status == "paid"
                else f"Qolgan qarz qoldig'i: {format_money(updated_deal.remaining_amount, updated_deal.currency)}."
            )
            reply_text = (
                f"✅ Buyurtma #{updated_deal.id} ({client_label}) bo'yicha to'lov qabul qilindi: "
                f"+{format_money(dec_amount, updated_deal.currency)} ({source}). {st_uz}"
            )
        else:
            reply_text = f"✅ {summary}"
        return ServiceResult(
            text=reply_text,
            client_card=client,
            deal=updated_deal,
            ok=True,
        )

    def edit_transaction(
        self,
        user_id: int,
        tx_id: int,
        *,
        amount: str | int | Decimal | None = None,
        currency: str | None = None,
        source: str | None = None,
        category: str | None = None,
        comment: str | None = None,
        tx_date: str | None = None,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        tx = self.repo.get_transaction(tx_id, company_id=active.company_id)
        if tx is None or tx.is_deleted:
            return ServiceResult(text=f"❌ Активная операция #{tx_id} не найдена.", ok=False)

        if not can_modify_transaction(active, tx):
            self._audit(
                user_id=user_id,
                event_type="access_denied",
                raw_message=raw_message,
                intent="edit_or_cancel_transaction",
                action_summary=f"Попытка изменить чужую операцию #{tx_id}",
            )
            return ServiceResult(
                text="⛔ Вы можете изменять только собственные операции. Чужие записи может менять только владелец.",
                ok=False,
            )

        dec_amount: Decimal | None = None
        if amount is not None and str(amount).strip() != "":
            try:
                dec_amount = parse_decimal(amount)
            except ValueError as exc:
                return ServiceResult(text=f"❌ {exc}", ok=False)

        norm_curr = normalize_currency(currency, default=tx.currency) if currency else None

        if tx.deal_id is not None and tx.kind == "income":
            deal = self.repo.get_deal(tx.deal_id)
            if deal is not None:
                effective_curr = norm_curr or tx.currency
                if effective_curr != deal.currency:
                    return ServiceResult(
                        text=f"⚠️ Нельзя сменить валюту операции #{tx.id} на {effective_curr}: заказ #{deal.id} в валюте {deal.currency}.",
                        ok=False,
                    )
                if dec_amount is not None:
                    other_paid = deal.paid_amount - tx.amount
                    if other_paid + dec_amount > deal.total_amount:
                        max_allowed = deal.total_amount - other_paid
                        return ServiceResult(
                            text=(
                                f"⚠️ Новая сумма ({format_money(dec_amount, deal.currency)}) превышает сумму заказа #{deal.id}. "
                                f"Максимум для этой оплаты: {format_money(max_allowed, deal.currency)}."
                            ),
                            ok=False,
                        )

        updated = self.repo.update_transaction(
            tx_id,
            amount=dec_amount,
            currency=norm_curr,
            source=source if source and source.strip() else None,
            category=category if category and category.strip() else None,
            comment=comment if comment is not None and comment.strip() else None,
            tx_date=tx_date if tx_date and tx_date.strip() else None,
        )
        summary = (
            f"Изменена операция #{updated.id}: {format_money(updated.amount, updated.currency)} "
            f"({updated.source}, {updated.category})"
        )
        self._audit(
            user_id=user_id,
            event_type="update",
            raw_message=raw_message,
            intent="edit_or_cancel_transaction",
            action_summary=summary,
            before_json=_to_json(tx),
            after_json=_to_json(updated),
        )
        is_uz = self._is_uz(user_id)
        return ServiceResult(
            text=(
                f"✅ Operatsiya #{updated.id} yangilandi: {format_money(updated.amount, updated.currency)} ({updated.source}, {updated.category})"
                if is_uz
                else f"✅ {summary}"
            ),
            ok=True,
        )

    def cancel_deal(self, user_id: int, deal_id: int, raw_message: str = "") -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        is_uz = self._is_uz(user_id)
        deal = self.repo.get_deal(deal_id, company_id=active.company_id)
        if deal is None or deal.status == "cancelled":
            return ServiceResult(
                text=(
                    f"❌ Faol buyurtma #{deal_id} topilmadi."
                    if is_uz
                    else f"❌ Активный заказ #{deal_id} не найден."
                ),
                ok=False,
            )

        if active.role != "owner" and deal.reported_by != active.telegram_id:
            self._audit(
                user_id=user_id,
                event_type="access_denied",
                raw_message=raw_message,
                intent="cancel_deal",
                action_summary=f"Попытка отменить чужой заказ #{deal_id}",
            )
            return ServiceResult(
                text=(
                    "⛔ Siz faqat o'zingiz kiritgan buyurtmalarni bekor qila olasiz."
                    if is_uz
                    else "⛔ Вы можете отменять только собственные заказы. Чужие может отменять только владелец."
                ),
                ok=False,
            )

        cancelled = self.repo.cancel_deal(deal_id)
        self._audit(
            user_id=user_id,
            event_type="delete",
            raw_message=raw_message,
            intent="cancel_deal",
            action_summary=f"Отменён заказ #{deal.id} «{deal.title}» ({format_money(deal.total_amount, deal.currency)})",
            before_json=_to_json(deal),
            after_json=_to_json(cancelled),
        )
        return ServiceResult(
            text=(
                f"🗑 Buyurtma #{deal.id} «{deal.title}» va unga bog'langan to'lovlar bekor qilindi."
                if is_uz
                else f"🗑 Заказ #{deal.id} «{deal.title}» и привязанные к нему оплаты отменены."
            ),
            ok=True,
        )

    def cancel_transaction(self, user_id: int, tx_id: int, raw_message: str = "") -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        tx = self.repo.get_transaction(tx_id, company_id=active.company_id)
        if tx is None or tx.is_deleted:
            return ServiceResult(text=f"❌ Активная операция #{tx_id} не найдена.", ok=False)

        if not can_modify_transaction(active, tx):
            self._audit(
                user_id=user_id,
                event_type="access_denied",
                raw_message=raw_message,
                intent="edit_or_cancel_transaction",
                action_summary=f"Попытка отменить чужую операцию #{tx_id}",
            )
            return ServiceResult(
                text="⛔ Вы можете отменять только собственные операции. Чужие записи может отменять только владелец.",
                ok=False,
            )

        deleted = self.repo.soft_delete_transaction(tx_id)
        self._audit(
            user_id=user_id,
            event_type="delete",
            raw_message=raw_message,
            intent="edit_or_cancel_transaction",
            action_summary=f"Отменена операция #{tx.id} ({format_money(tx.amount, tx.currency)})",
            before_json=_to_json(tx),
            after_json=_to_json(deleted),
        )
        is_uz = self._is_uz(user_id)
        return ServiceResult(
            text=(
                f"🗑 Operatsiya #{tx.id} ({format_money(tx.amount, tx.currency)}) bekor qilindi."
                if is_uz
                else f"🗑 Операция #{tx.id} ({format_money(tx.amount, tx.currency)}) отменена."
            ),
            ok=True,
        )

    # ---- Excel / CSV Batch Import ----

    def _resolve_or_create_client_for_import(
        self,
        *,
        user_id: int,
        company_id: int,
        name: str,
        phone: str | None = None,
        telegram_username: str | None = None,
        whatsapp_phone: str | None = None,
        company_name: str | None = None,
        notes: str | None = None,
    ) -> tuple[Client, bool]:
        """Match an existing client or create a new one during batch import. Returns (client, created)."""
        norm_phone = normalize_phone(phone) if phone else None
        clean_user = telegram_username.strip().lstrip("@").lower() if telegram_username else None

        matches = self._find_client_matches(
            client_name=name,
            client_phone=norm_phone,
            client_username=clean_user,
            company_id=company_id,
        )
        if len(matches) == 1:
            existing = matches[0]
            # Enrich missing contact details without overwriting existing ones
            updated = self.repo.update_client(
                existing.id,
                phone=norm_phone if (norm_phone and not existing.phone) else None,
                telegram_username=clean_user if (clean_user and not existing.telegram_username) else None,
                whatsapp_phone=normalize_phone(whatsapp_phone) if (whatsapp_phone and not existing.whatsapp_phone) else None,
                company_name=company_name if (company_name and not existing.company_name) else None,
                notes=notes if (notes and not existing.notes) else None,
            )
            return (updated or existing), False

        if len(matches) > 1 and not norm_phone and not clean_user:
            # Reuse the most recently created matching client in batch mode so import stays non-blocking
            return matches[-1], False

        created = self.repo.create_client(
            name=name.strip(),
            created_by=user_id,
            company_name=company_name,
            phone=norm_phone,
            telegram_username=clean_user,
            whatsapp_phone=normalize_phone(whatsapp_phone) if whatsapp_phone else None,
            notes=notes,
            company_id=company_id,
        )
        return created, True

    def import_excel_data(
        self,
        *,
        user_id: int,
        parsed: ExcelParseResult,
        raw_message: str = "",
    ) -> ServiceResult:
        member = self.repo.get_member(user_id)
        try:
            active = require_active_member(member)
        except PermissionErrorCRM as exc:
            return ServiceResult(text=str(exc), ok=False)

        cid = active.company_id
        is_uz = self._is_uz(user_id)
        if parsed.total_items == 0:
            return ServiceResult(
                text=(
                    "⚠️ Yuklash uchun ma'lumot topilmadi."
                    if is_uz
                    else "⚠️ В файле нет данных для импорта."
                ),
                ok=False,
            )

        clients_created = 0
        clients_updated = 0
        deals_created = 0
        txs_created = 0
        deduped_txs = 0
        today = self.current_date(company_id=cid)

        # 1. Standalone clients
        for c_row in parsed.clients:
            _, created = self._resolve_or_create_client_for_import(
                user_id=user_id,
                company_id=cid,
                name=c_row.name,
                phone=c_row.phone,
                telegram_username=c_row.telegram_username,
                whatsapp_phone=c_row.whatsapp_phone,
                company_name=c_row.company_name,
                notes=c_row.notes,
            )
            if created:
                clients_created += 1
            else:
                clients_updated += 1

        # 2. Deals (track initial payments so round-trip workbooks don't double-count)
        imported_deal_payments: list[tuple[int, Decimal, str]] = []
        for d_row in parsed.deals:
            client, created = self._resolve_or_create_client_for_import(
                user_id=user_id,
                company_id=cid,
                name=d_row.client_name,
                phone=d_row.client_phone,
                telegram_username=d_row.client_username,
            )
            if created:
                clients_created += 1
            deal = self.repo.create_deal(
                client_id=client.id,
                title=d_row.title,
                total_amount=d_row.total_amount,
                currency=d_row.currency,
                reported_by=user_id,
                due_date=d_row.due_date,
                notes=d_row.notes,
                company_id=cid,
            )
            deals_created += 1
            if d_row.paid_amount > Decimal("0.00"):
                self.repo.create_transaction(
                    kind="income",
                    amount=d_row.paid_amount,
                    currency=d_row.currency,
                    source=d_row.source or "наличные",
                    category="оплата заказа",
                    created_by=user_id,
                    client_id=client.id,
                    deal_id=deal.id,
                    comment=f"Импорт из {parsed.file_name}: {d_row.title}",
                    tx_date=today,
                    company_id=cid,
                )
                txs_created += 1
                imported_deal_payments.append((client.id, d_row.paid_amount, d_row.currency))

        # 3. Standalone transactions
        deal_payment_categories = {"оплата заказа", "buyurtma to'lovi", "доплата по заказу"}
        for t_row in parsed.transactions:
            client_id: int | None = None
            if t_row.client_name:
                client, created = self._resolve_or_create_client_for_import(
                    user_id=user_id,
                    company_id=cid,
                    name=t_row.client_name,
                    phone=t_row.client_phone,
                    telegram_username=t_row.client_username,
                )
                client_id = client.id
                if created:
                    clients_created += 1

            # Avoid double-counting initial deal payment if workbook contains both Deals & Transactions sheets
            if (
                t_row.kind == "income"
                and client_id is not None
                and t_row.category.strip().lower() in deal_payment_categories
                and (client_id, t_row.amount, t_row.currency) in imported_deal_payments
            ):
                imported_deal_payments.remove((client_id, t_row.amount, t_row.currency))
                deduped_txs += 1
                continue

            self.repo.create_transaction(
                kind="expense" if t_row.kind == "expense" else "income",
                amount=t_row.amount,
                currency=t_row.currency,
                source=t_row.source or "наличные",
                category=t_row.category or ("оплата" if t_row.kind == "income" else "расход"),
                created_by=user_id,
                client_id=client_id,
                deal_id=None,
                comment=t_row.comment or f"Импорт из {parsed.file_name}",
                tx_date=t_row.tx_date or today,
                company_id=cid,
            )
            txs_created += 1

        summary_audit = (
            f"Импорт Excel «{parsed.file_name}»: заказов +{deals_created}, операций +{txs_created}, "
            f"новых клиентов +{clients_created}"
        )
        self._audit(
            user_id=user_id,
            event_type="import",
            raw_message=raw_message or f"[Excel] {parsed.file_name}",
            intent="import_excel",
            action_summary=summary_audit,
        )

        safe_name = html.escape(parsed.file_name)
        if is_uz:
            lines = [
                f"✅ <b>«{safe_name}» muvaffaqiyatli yuklandi!</b>",
                f"• Buyurtmalar qo'shildi: <b>{deals_created}</b>",
                f"• Operatsiyalar qo'shildi: <b>{txs_created}</b>",
                f"• Yangi mijozlar: <b>{clients_created}</b>",
            ]
            if clients_updated:
                lines.append(f"• Yangilangan mijozlar: <b>{clients_updated}</b>")
            if deduped_txs:
                lines.append(f"• Dublikat buyurtma to'lovlari o'tkazib yuborildi: {deduped_txs}")
        else:
            lines = [
                f"✅ <b>Файл «{safe_name}» успешно загружен в CRM!</b>",
                f"• Заказов добавлено: <b>{deals_created}</b>",
                f"• Операций добавлено: <b>{txs_created}</b>",
                f"• Новых клиентов: <b>{clients_created}</b>",
            ]
            if clients_updated:
                lines.append(f"• Обновлено клиентов: <b>{clients_updated}</b>")
            if deduped_txs:
                lines.append(f"• Пропущено дублей оплат заказов: {deduped_txs}")

        return ServiceResult(text="\n".join(lines), ok=True, parse_mode="HTML")

    # ---- Summaries for Info Cards ----

    def get_client_summary(self, user_id: int, client_id: int) -> dict[str, Any]:
        active = require_active_member(self.repo.get_member(user_id))
        cid = active.company_id
        client = self.repo.get_client(client_id, company_id=cid)
        if client is None:
            raise ValueError(f"Клиент #{client_id} не найден.")
        txs = self.repo.list_transactions(client_id=client_id, company_id=cid)
        deals = self.repo.list_deals(client_id=client_id, company_id=cid)
        open_deals = [d for d in deals if d.status in ("open", "partial")]
        paid_by_curr: dict[str, Decimal] = {}
        for t in txs:
            if t.kind == "income":
                paid_by_curr[t.currency] = paid_by_curr.get(t.currency, Decimal("0.00")) + t.amount
        debt_by_curr: dict[str, Decimal] = {}
        for d in open_deals:
            debt_by_curr[d.currency] = debt_by_curr.get(d.currency, Decimal("0.00")) + d.remaining_amount
        same_name = self.repo.find_clients_by_normalized_name(client.normalized_name, company_id=cid)
        return {
            "client": client,
            "has_duplicate_name": len(same_name) > 1,
            "paid_by_currency": paid_by_curr,
            "debt_by_currency": debt_by_curr,
            "total_deals": len(deals),
            "open_deals": open_deals,
            "recent_txs": txs[:5],
        }

    def get_member_summary(self, user_id: int, member_id: int) -> dict[str, Any]:
        active = require_active_member(self.repo.get_member(user_id))
        cid = active.company_id
        target = self.repo.get_member(member_id, company_id=cid)
        if target is None:
            raise ValueError(f"Участник #{member_id} не найден.")
        txs = self.repo.list_transactions(created_by=member_id, company_id=cid)
        open_deals = self.repo.list_deals(reported_by=member_id, only_open=True, company_id=cid)
        income_by_curr: dict[str, Decimal] = {}
        expense_by_curr: dict[str, Decimal] = {}
        for t in txs:
            if t.kind == "income":
                income_by_curr[t.currency] = income_by_curr.get(t.currency, Decimal("0.00")) + t.amount
            else:
                expense_by_curr[t.currency] = expense_by_curr.get(t.currency, Decimal("0.00")) + t.amount
        same_name = self.repo.find_members_by_normalized_name(
            target.normalized_name, active_only=True, company_id=cid
        )
        return {
            "member": target,
            "has_duplicate_name": len(same_name) > 1,
            "tx_count": len(txs),
            "income_by_currency": income_by_curr,
            "expense_by_currency": expense_by_curr,
            "open_deals": open_deals,
        }

    # ---- Disambiguation Replay ----

    def resolve_disambiguation(self, user_id: int, choice_index: int) -> ServiceResult:
        pending = self.disambiguation.pop(user_id)
        if pending is None:
            return ServiceResult(text="ℹ️ Нет активного выбора. Напишите запрос заново.", ok=False)
        if choice_index < 1 or choice_index > len(pending.options):
            self.disambiguation.put(pending)
            return ServiceResult(
                text=f"❌ Введите номер от 1 до {len(pending.options)}.",
                disambiguation=pending,
                ok=False,
            )
        chosen = pending.options[choice_index - 1]
        payload = dict(pending.payload)

        if pending.action == "record_transaction":
            return self.record_transaction(
                user_id=user_id,
                kind=payload["kind"],
                amount=payload["amount"],
                currency=payload["currency"],
                source=payload["source"],
                category=payload["category"],
                client_id=chosen.entity_id,
                deal_id=payload.get("deal_id"),
                comment=payload.get("comment"),
                tx_date=payload.get("tx_date"),
                raw_message=pending.raw_message,
            )
        if pending.action == "create_deal":
            return self.create_deal(
                user_id=user_id,
                title=payload["title"],
                total_amount=payload["total_amount"],
                currency=payload["currency"],
                client_id=chosen.entity_id,
                initial_payment=payload.get("initial_payment"),
                source=payload.get("source", "наличные"),
                due_date=payload.get("due_date"),
                notes=payload.get("notes"),
                raw_message=pending.raw_message,
            )
        if pending.action == "record_deal_payment":
            if pending.entity_kind == "deal":
                return self.record_deal_payment(
                    user_id=user_id,
                    deal_id=chosen.entity_id,
                    amount=payload["amount"],
                    currency=payload.get("currency"),
                    source=payload.get("source", "наличные"),
                    comment=payload.get("comment"),
                    raw_message=pending.raw_message,
                )
            return self.record_deal_payment(
                user_id=user_id,
                client_id=chosen.entity_id,
                amount=payload["amount"],
                currency=payload.get("currency"),
                source=payload.get("source", "наличные"),
                comment=payload.get("comment"),
                raw_message=pending.raw_message,
            )
        if pending.action == "show_client_card":
            client = self.repo.get_client(chosen.entity_id)
            return ServiceResult(
                text=f"Карточка клиента #{chosen.entity_id}",
                client_card=client,
                ok=client is not None,
            )
        if pending.action == "show_member_card":
            member = self.repo.get_member(chosen.entity_id)
            return ServiceResult(
                text=f"Карточка участника #{chosen.entity_id}",
                member_card=member,
                ok=member is not None,
            )
        if pending.action == "remove_member":
            return self.remove_member(
                owner_id=user_id,
                target_member_id=chosen.entity_id,
                raw_message=pending.raw_message,
            )
        return ServiceResult(text="❌ Неизвестное отложенное действие.", ok=False)
