# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Hour packages: monthly credits (lots), debits on approved estimates, expirations and the statement.

Rules (agreed with the business):
- A contract credits ``hours_per_month`` every month; each credit is a lot valid for
  ``accumulation_months`` (the October credit with 3 months is usable until December 31).
- Approving an estimate of an evolution debits the estimated hours, consuming the lot that expires first.
  Hours beyond the balance are recorded as excess (for the finance system) and do not change the balance.
- Maintenance and internal work are counted (time logs, reports) but never debited.
"""

# Python imports
import calendar
import datetime
import re
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

# Django imports
from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

ZERO = Decimal("0")
CENT = Decimal("0.01")
# Largest amount accepted for a single entry (fits the ledger columns with room for sums).
MAX_HOURS = Decimal("9999")
# Months, expirations and "today" follow the business calendar, not the server's UTC clock.
BILLING_TZ = ZoneInfo(getattr(settings, "CONJO_BILLING_TIMEZONE", "America/Sao_Paulo"))


# --------------------------------------------------------------------------- #
# Durations
# --------------------------------------------------------------------------- #

DURATION_RE = re.compile(
    r"^\s*(?:(?P<h>\d+(?:[.,]\d+)?)\s*h(?:oras?)?)?\s*(?:(?P<m>\d+)\s*(?:m(?:in(?:utos?)?)?)?)?\s*$",
    re.IGNORECASE,
)


def parse_duration(text):
    """Minutes from "1h30", "1h 30m", "90m", "1,5h", "45min" or "2"; ``None`` when invalid."""
    if text is None:
        return None
    if isinstance(text, int):
        return text if text > 0 else None
    raw = str(text).strip()
    if not raw:
        return None
    if raw.isdigit():
        # A bare number is minutes ("90"), unless it is small enough to read as hours ("2").
        value = int(raw)
        minutes = value * 60 if value <= 12 else value
        return minutes or None
    match = DURATION_RE.match(raw)
    if not match or not (match.group("h") or match.group("m")):
        return None
    hours = Decimal((match.group("h") or "0").replace(",", "."))
    minutes = int((hours * 60).to_integral_value(ROUND_HALF_UP)) + int(match.group("m") or 0)
    return minutes or None


def format_minutes(minutes):
    hours, rest = divmod(int(minutes or 0), 60)
    if hours and rest:
        return f"{hours}h{rest:02d}"
    return f"{hours}h" if hours else f"{rest}min"


def hours_of(minutes):
    return (Decimal(minutes or 0) / 60).quantize(CENT, ROUND_HALF_UP)


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #


def month_start(day):
    return day.replace(day=1)


def add_months(day, months):
    years, month = divmod(day.month - 1 + months, 12)
    return datetime.date(day.year + years, month + 1, 1)


def lot_expiry(period, accumulation_months):
    """Last day a credit for ``period`` (a month) can be used."""
    last_month = add_months(period, max(int(accumulation_months or 1), 1) - 1)
    return last_month.replace(day=calendar.monthrange(last_month.year, last_month.month)[1])


def today():
    return timezone.localdate(timezone=BILLING_TZ)


def local_date(moment):
    return timezone.localdate(moment, timezone=BILLING_TZ)


def parse_hours(value, allow_negative=False):
    """Hours typed by a person ("8", "1,5", "-2"): ``None`` unless finite, non zero and within MAX_HOURS."""
    try:
        hours = Decimal(str(value).strip().replace(",", "."))
    except (ArithmeticError, TypeError, ValueError):
        return None
    if not hours.is_finite():
        return None
    hours = hours.quantize(CENT, ROUND_HALF_UP)
    if hours == 0 or abs(hours) > MAX_HOURS or (hours < 0 and not allow_negative):
        return None
    return hours


# --------------------------------------------------------------------------- #
# Lookups
# --------------------------------------------------------------------------- #


def active_contract(client, on=None):
    from plane.db.models import ClientContract

    on = on or today()
    return (
        ClientContract.objects.filter(client=client, is_active=True, starts_on__lte=on)
        .exclude(ends_on__lt=on)
        .order_by("-starts_on")
        .first()
    )


def client_for_project(project_id):
    """The client a whole project belongs to (projects dedicated to one client)."""
    from plane.db.models import ClientProject

    link = ClientProject.objects.filter(project_id=project_id).select_related("client").first()
    return link.client if link else None


def clients_for_project(project_id):
    """Clients with work in a project: the project's own client, clients chosen on its cards and on its labels."""
    from plane.db.models import Client

    return Client.objects.filter(
        Q(client_projects__project_id=project_id, client_projects__deleted_at__isnull=True)
        | Q(issue_links__project_id=project_id, issue_links__deleted_at__isnull=True)
        | Q(client_labels__label__project_id=project_id, client_labels__deleted_at__isnull=True)
    ).distinct()


def client_resolution(issue):
    """Who a work item is for: ``(client, via)``.

    The client chosen on the item ("card") wins; otherwise the client of the whole project ("project").
    """
    from plane.db.models import IssueClient

    link = IssueClient.objects.filter(issue_id=issue.id).select_related("client").first()
    if link is not None:
        return link.client, "card"
    client = client_for_project(issue.project_id)
    if client is not None:
        return client, "project"
    return None, None


def client_for_issue(issue):
    return client_resolution(issue)[0]


def client_issues(client):
    """Work items of a client (same rule as ``client_resolution``), as a queryset usable in subqueries."""
    from plane.db.models import Issue, IssueClient

    chosen = IssueClient.objects.filter(client=client).values("issue_id")
    chosen_other = IssueClient.objects.exclude(client=client).values("issue_id")
    projects = client.client_projects.values("project_id")
    return Issue.objects.filter(Q(id__in=chosen) | (Q(project_id__in=projects) & ~Q(id__in=chosen_other)))


def client_project_ids(client):
    """Projects where the client has work: its own projects and the projects of its cards and labels."""
    from plane.db.models import ClientLabel, IssueClient

    own = set(client.client_projects.values_list("project_id", flat=True))
    cards = set(IssueClient.objects.filter(client=client).values_list("project_id", flat=True))
    labels = set(ClientLabel.objects.filter(client=client).values_list("label__project_id", flat=True))
    return own | cards | labels


def contract_for_issue(issue, on=None):
    client = client_for_issue(issue)
    return active_contract(client, on) if client else None


def work_kind(issue):
    from plane.db.models import IssueWorkKind

    entry = IssueWorkKind.objects.filter(issue_id=issue.id).first()
    return entry.kind if entry else None


# --------------------------------------------------------------------------- #
# Balance and lots
# --------------------------------------------------------------------------- #


def effect(entry):
    """Effect of a statement entry on the balance (excess hours are informational)."""
    from plane.db.models import HourLedgerEntry

    return ZERO if entry.kind == HourLedgerEntry.EXCESS else entry.hours


def available_lots(contract, on=None, lock=False):
    from plane.db.models import HourLedgerEntry

    on = on or today()
    lots = HourLedgerEntry.objects.filter(contract=contract, remaining__gt=0, expires_on__gte=on)
    if lock:
        lots = lots.select_for_update()
    return lots.order_by("expires_on", "period", "created_at")


def balance(contract, on=None):
    total = available_lots(contract, on).aggregate(total=Sum("remaining"))["total"]
    return total or ZERO


def consume(contract, hours, on):
    """Take ``hours`` from the lots that expire first. Returns ``(allocations, consumed)``."""
    remaining = Decimal(hours)
    allocations = []
    for lot in available_lots(contract, on, lock=True):
        if remaining <= 0:
            break
        take = min(lot.remaining, remaining)
        lot.remaining -= take
        lot.save(update_fields=["remaining", "updated_at"])
        allocations.append({"lot": str(lot.id), "hours": str(take)})
        remaining -= take
    return allocations, Decimal(hours) - remaining


# --------------------------------------------------------------------------- #
# Operations
# --------------------------------------------------------------------------- #


def lock_contract(contract):
    """Serialize every change to a contract's statement (credits, debits, reversals, adjustments).

    Pages fire several requests at once and each one brings the statement up to date; without this
    two of them could credit the same month twice. Must run inside a transaction.
    """
    from plane.db.models import ClientContract

    return ClientContract.objects.select_for_update().get(pk=contract.pk)


@transaction.atomic
def ensure_monthly_credits(contract, on=None):
    """Credit every month from the contract start (or its creation) up to ``on``. Idempotent."""
    from plane.db.models import HourLedgerEntry

    on = on or today()
    contract = lock_contract(contract)
    if not contract.is_active:
        # A replaced or paused package earns nothing; reactivating it does not backfill the gap either.
        return []
    first = month_start(contract.starts_on)
    created = month_start(local_date(contract.created_at)) if contract.created_at else first
    # A contract registered today for a client that started long ago does not invent past credits:
    # the current balance comes in as an adjustment.
    period = max(first, created)
    last = month_start(on) if on.day >= contract.credit_day else add_months(month_start(on), -1)
    if contract.ends_on:
        last = min(last, month_start(contract.ends_on))
    # One monthly credit per client and month, across contracts: a package that replaces another in
    # the middle of a month starts crediting the following month (the old one already credited this one).
    existing = set(
        HourLedgerEntry.objects.filter(contract__client_id=contract.client_id, kind=HourLedgerEntry.CREDIT).values_list(
            "period", flat=True
        )
    )
    created_entries = []
    while period <= last:
        if period not in existing:
            created_entries.append(
                HourLedgerEntry.objects.create(
                    workspace_id=contract.workspace_id,
                    contract=contract,
                    kind=HourLedgerEntry.CREDIT,
                    hours=contract.hours_per_month,
                    remaining=contract.hours_per_month,
                    period=period,
                    expires_on=lot_expiry(period, contract.accumulation_months),
                    occurred_on=period.replace(day=min(contract.credit_day, 28)),
                    note=f"Crédito mensal de {period.strftime('%m/%Y')}",
                )
            )
        period = add_months(period, 1)
    return created_entries


@transaction.atomic
def expire_lots(contract, on=None):
    """Write off what is left of lots past their validity."""
    from plane.db.models import HourLedgerEntry

    on = on or today()
    lock_contract(contract)
    expired = []
    for lot in HourLedgerEntry.objects.select_for_update().filter(
        contract=contract, remaining__gt=0, expires_on__lt=on
    ):
        left = lot.remaining
        lot.remaining = ZERO
        lot.save(update_fields=["remaining", "updated_at"])
        label = lot.period.strftime("%m/%Y") if lot.period else lot.occurred_on.strftime("%d/%m/%Y")
        expired.append(
            HourLedgerEntry.objects.create(
                workspace_id=contract.workspace_id,
                contract=contract,
                kind=HourLedgerEntry.EXPIRATION,
                hours=-left,
                occurred_on=lot.expires_on,
                note=f"Sobra do crédito de {label} não usada no prazo",
                allocations=[{"lot": str(lot.id), "hours": str(left)}],
            )
        )
    return expired


def open_debits(issue):
    """Debits of the work item not reversed yet (one per approved estimate)."""
    from plane.db.models import HourLedgerEntry

    return HourLedgerEntry.objects.filter(
        issue_id=issue.id, kind=HourLedgerEntry.DEBIT, reversals__isnull=True
    ).order_by("created_at")


def open_debit(issue):
    """The latest open debit of the work item (``None`` when nothing is debited)."""
    return open_debits(issue).last()


def approved_budgets(issue):
    from plane.db.models import IntakePortalBudget

    return IntakePortalBudget.objects.filter(issue_id=issue.id, status="APPROVED").order_by("approved_at", "created_at")


@transaction.atomic
def debit_for_estimate(issue, hours, approved_by_email="", on=None, budget=None, note_suffix=""):
    """Debit an approved estimate (evolution only). Idempotent per estimate.

    A work item can have several approved estimates; each one is debited once (``budget``). Without
    ``budget`` (legacy callers) it is idempotent per work item.
    Returns the debit entry, or ``None`` when nothing is debited (no contract, maintenance/internal work,
    already debited).
    """
    from plane.db.models import HourLedgerEntry, IssueWorkKind

    on = on or today()
    kind = work_kind(issue)
    if kind in (IssueWorkKind.MAINTENANCE, IssueWorkKind.INTERNAL):
        return None
    contract = contract_for_issue(issue, on)
    if contract is None:
        return None
    # Checked again under the lock: two approvals (or kind changes) at once debit only once.
    contract = lock_contract(contract)
    if kind is None:
        # An approved estimate is an evolution unless the team said otherwise.
        IssueWorkKind.objects.get_or_create(
            issue=issue, defaults={"project_id": issue.project_id, "kind": IssueWorkKind.EVOLUTION}
        )
    debits = open_debits(issue)
    if (debits.filter(budget_id=budget.id) if budget is not None else debits).exists():
        return None

    hours = Decimal(hours).quantize(CENT, ROUND_HALF_UP)
    ensure_monthly_credits(contract, on)
    expire_lots(contract, on)
    allocations, consumed = consume(contract, hours, on)
    who = f" por {approved_by_email}" if approved_by_email else ""
    debit = HourLedgerEntry.objects.create(
        workspace_id=contract.workspace_id,
        contract=contract,
        kind=HourLedgerEntry.DEBIT,
        hours=-consumed,
        occurred_on=on,
        issue=issue,
        budget=budget,
        allocations=allocations,
        approved_by_email=approved_by_email or "",
        note=f"Orçamento de {format_minutes(int(hours * 60))} aprovado{who}{note_suffix}",
    )
    excess = hours - consumed
    if excess > 0:
        HourLedgerEntry.objects.create(
            workspace_id=contract.workspace_id,
            contract=contract,
            kind=HourLedgerEntry.EXCESS,
            hours=excess,
            occurred_on=on,
            issue=issue,
            budget=budget,
            approved_by_email=approved_by_email or "",
            note=f"{format_minutes(int(excess * 60))} além do saldo do pacote",
        )
    return debit


@transaction.atomic
def reverse_debit(debit, note="", on=None, restore=True):
    """Give a debit's hours back to its lots (the ones still valid). Returns the reversal entry.

    ``restore=False`` records the reversal without giving anything back (a contract no longer active).
    """
    from plane.db.models import HourLedgerEntry

    on = on or today()
    lock_contract(debit.contract)
    if debit.kind != HourLedgerEntry.DEBIT or debit.reversals.exists():
        return None
    restored = ZERO
    for allocation in (debit.allocations or []) if restore else []:
        lot = HourLedgerEntry.objects.select_for_update().filter(pk=allocation.get("lot")).first()
        if lot is None or (lot.expires_on and lot.expires_on < on):
            continue
        hours = Decimal(allocation.get("hours") or "0")
        lot.remaining = (lot.remaining or ZERO) + hours
        lot.save(update_fields=["remaining", "updated_at"])
        restored += hours
    # The excess of that estimate no longer applies either. What finance already received gets a
    # counter-entry instead of disappearing, so the next export cancels it.
    # With several estimates on the work item, only this debit's estimate is touched.
    scope = {"budget_id": debit.budget_id} if debit.budget_id else {"issue_id": debit.issue_id}
    excess = HourLedgerEntry.objects.filter(contract=debit.contract, kind=HourLedgerEntry.EXCESS, hours__gt=0, **scope)
    excess.filter(exported_at__isnull=True).delete()
    exported = excess.filter(exported_at__isnull=False).aggregate(total=Sum("hours"))["total"] or ZERO
    cancelled = (
        HourLedgerEntry.objects.filter(
            contract=debit.contract, kind=HourLedgerEntry.EXCESS, hours__lt=0, **scope
        ).aggregate(total=Sum("hours"))["total"]
        or ZERO
    )
    if exported + cancelled > 0:
        HourLedgerEntry.objects.create(
            workspace_id=debit.workspace_id,
            contract=debit.contract,
            kind=HourLedgerEntry.EXCESS,
            hours=-(exported + cancelled),
            occurred_on=on,
            issue_id=debit.issue_id,
            budget_id=debit.budget_id,
            note="Excedente cancelado pelo estorno",
        )
    return HourLedgerEntry.objects.create(
        workspace_id=debit.workspace_id,
        contract=debit.contract,
        kind=HourLedgerEntry.REVERSAL,
        hours=restored,
        occurred_on=on,
        issue_id=debit.issue_id,
        reversed_entry=debit,
        note=note or "Estorno do débito",
    )


@transaction.atomic
def adjust(contract, hours, note, on=None):
    """Manual adjustment: positive opens a lot valid like a monthly credit; negative consumes lots.

    A negative adjustment larger than the balance raises ``ValueError`` (nothing is written).
    """
    from plane.db.models import HourLedgerEntry

    on = on or today()
    hours = Decimal(hours).quantize(CENT, ROUND_HALF_UP)
    contract = lock_contract(contract)
    if hours < 0 and -hours > balance(contract, on):
        raise ValueError("insufficient balance")
    if hours > 0:
        period = month_start(on)
        return HourLedgerEntry.objects.create(
            workspace_id=contract.workspace_id,
            contract=contract,
            kind=HourLedgerEntry.ADJUSTMENT,
            hours=hours,
            remaining=hours,
            period=period,
            expires_on=lot_expiry(period, contract.accumulation_months),
            occurred_on=on,
            note=note,
        )
    allocations, consumed = consume(contract, -hours, on)
    return HourLedgerEntry.objects.create(
        workspace_id=contract.workspace_id,
        contract=contract,
        kind=HourLedgerEntry.ADJUSTMENT,
        hours=-consumed,
        occurred_on=on,
        allocations=allocations,
        note=note,
    )


@transaction.atomic
def refresh_contract(contract, on=None):
    """Bring a contract's statement up to date (credits due, expirations)."""
    ensure_monthly_credits(contract, on)
    expire_lots(contract, on)


@transaction.atomic
def close_contract(contract, replaced_by=None, on=None):
    """End a package: what is left moves to the package that replaces it (same expiry), or expires.

    Leaving the old lots alive would make hours disappear silently, since only active contracts are
    refreshed.
    """
    from plane.db.models import HourLedgerEntry

    on = on or today()
    contract = lock_contract(contract)
    refresh_contract(contract, on)
    moved = ZERO
    for lot in available_lots(contract, on, lock=True):
        left = lot.remaining
        lot.remaining = ZERO
        lot.save(update_fields=["remaining", "updated_at"])
        label = lot.period.strftime("%m/%Y") if lot.period else lot.occurred_on.strftime("%d/%m/%Y")
        target = f"transferida para {replaced_by.name}" if replaced_by else "encerrada com o contrato"
        HourLedgerEntry.objects.create(
            workspace_id=contract.workspace_id,
            contract=contract,
            kind=HourLedgerEntry.EXPIRATION,
            hours=-left,
            occurred_on=on,
            note=f"Sobra do crédito de {label} {target}",
            allocations=[{"lot": str(lot.id), "hours": str(left)}],
        )
        if replaced_by is not None:
            HourLedgerEntry.objects.create(
                workspace_id=replaced_by.workspace_id,
                contract=replaced_by,
                kind=HourLedgerEntry.ADJUSTMENT,
                hours=left,
                remaining=left,
                period=lot.period,
                expires_on=lot.expires_on,
                occurred_on=on,
                note=f"Saldo de {label} trazido de {contract.name}",
            )
        moved += left
    contract.is_active = False
    if not contract.ends_on or contract.ends_on > on:
        contract.ends_on = on
    contract.save(update_fields=["is_active", "ends_on", "updated_at"])
    return moved


def kind_change_touches_statement(issue):
    """Whether changing the work kind would debit or give back client hours (an admin decision)."""
    if open_debit(issue) is not None:
        return True
    return contract_for_issue(issue) is not None and approved_budgets(issue).exists()


@transaction.atomic
def change_work_kind(issue, kind, reason=""):
    """Set evolution, maintenance or internal and keep the statement consistent with it.

    Leaving evolution reverses the open debit; coming back to it debits the approved estimate again.
    """
    from plane.db.models import IssueWorkKind

    IssueWorkKind.objects.update_or_create(issue=issue, defaults={"kind": kind, "project_id": issue.project_id})
    if kind != IssueWorkKind.EVOLUTION:
        label = dict(IssueWorkKind.KIND_CHOICES)[kind]
        for debit in list(open_debits(issue)):
            reverse_debit(debit, note=f"Tipo alterado para {label}: não desconta do pacote{reason}")
    else:
        # each approved estimate not debited yet (debit_for_estimate skips the ones already debited)
        for budget in approved_budgets(issue):
            debit_for_estimate(issue, budget.estimated_hours, budget.approved_by_email or "", budget=budget)


# --------------------------------------------------------------------------- #
# Summaries
# --------------------------------------------------------------------------- #


def package_summary(contract, on=None):
    """Numbers shown on the client page, the statement header and the portal."""
    from plane.db.models import HourLedgerEntry

    on = on or today()
    lots = list(available_lots(contract, on))
    month = month_start(on)
    debited = (
        HourLedgerEntry.objects.filter(contract=contract, kind=HourLedgerEntry.DEBIT, occurred_on__gte=month).aggregate(
            total=Sum("hours")
        )["total"]
        or ZERO
    )
    # Only reversals of this month's debits count, so the number never goes below zero.
    reversed_ = (
        HourLedgerEntry.objects.filter(
            contract=contract,
            kind=HourLedgerEntry.REVERSAL,
            occurred_on__gte=month,
            reversed_entry__occurred_on__gte=month,
        ).aggregate(total=Sum("hours"))["total"]
        or ZERO
    )
    available = sum((lot.remaining for lot in lots), ZERO)
    # Everything that expires on the first expiry date (lots often share it, e.g. a credit and an adjustment).
    first_expiry = lots[0].expires_on if lots else None
    next_expiring = (
        {
            "hours": str(sum((lot.remaining for lot in lots if lot.expires_on == first_expiry), ZERO)),
            "expires_on": first_expiry.isoformat() if first_expiry else None,
        }
        if lots
        else None
    )
    threshold = (contract.hours_per_month * contract.low_balance_percent / 100).quantize(CENT, ROUND_HALF_UP)
    return {
        "contract_id": str(contract.id),
        "contract_name": contract.name,
        "hours_per_month": str(contract.hours_per_month),
        "accumulation_months": contract.accumulation_months,
        "max_balance": str(contract.hours_per_month * contract.accumulation_months),
        "available": str(available),
        "debited_this_month": str(-(debited + reversed_)),
        "low_balance": available <= threshold,
        "next_expiring": next_expiring,
        "lots": [
            {
                "id": str(lot.id),
                "kind": lot.kind,
                "period": lot.period.isoformat() if lot.period else None,
                "hours": str(lot.hours),
                "remaining": str(lot.remaining),
                "expires_on": lot.expires_on.isoformat() if lot.expires_on else None,
            }
            for lot in lots
        ],
    }


def statement(contract, start=None, end=None):
    """Entries between ``start`` and ``end`` (inclusive), newest first, each with the balance after it."""
    from plane.db.models import HourLedgerEntry

    entries = list(HourLedgerEntry.objects.filter(contract=contract).order_by("occurred_on", "created_at"))
    running = ZERO
    rows = []
    for entry in entries:
        running += effect(entry)
        if (start and entry.occurred_on < start) or (end and entry.occurred_on > end):
            continue
        rows.append((entry, running))
    rows.reverse()
    return rows


def can_approve_estimate(issue, email):
    """Approving debits the client's package, so only contacts marked "can approve" may do it.

    Work items without a client keep the original rule (whoever opened the ticket decides).
    """
    from plane.db.models import ClientContact

    client = client_for_issue(issue)
    if client is None:
        return True
    return bool(email) and ClientContact.objects.filter(client=client, email__iexact=email, can_approve=True).exists()


def client_for_contact(project_id, email):
    """The client of a requester in a project, by their registered e-mail (None when unknown or ambiguous)."""
    from plane.db.models import ClientContact

    if not email:
        return None
    client_ids = set(
        ClientContact.objects.filter(email__iexact=email, client__in=clients_for_project(project_id)).values_list(
            "client_id", flat=True
        )
    )
    if len(client_ids) != 1:
        return None
    from plane.db.models import Client

    return Client.objects.filter(pk=client_ids.pop()).first()


def client_label(client, project_id):
    """The client's label in a project (the one kept in sync with the card's client), if any."""
    from plane.db.models import ClientLabel

    link = ClientLabel.objects.filter(client=client, label__project_id=project_id).select_related("label").first()
    return link.label if link else None


def client_for_label(label):
    from plane.db.models import ClientLabel

    link = ClientLabel.objects.filter(label=label).select_related("client").first() if label else None
    return link.client if link else None


def client_for_new_request(project_id, label, email):
    """Client of a portal request: the tag of the link it came from, or the requester's registered e-mail."""
    return client_for_label(label) or client_for_contact(project_id, email)


@transaction.atomic
def set_issue_client(issue, client, apply_label=True):
    """Choose (or clear, with ``None``) the work item's client; its label follows and the debit moves with it."""
    from plane.db.models import IssueClient, IssueLabel

    current = IssueClient.objects.filter(issue_id=issue.id).select_related("client").first()
    if current is not None and (client is None or current.client_id != client.id):
        # The previous client's label leaves with it, otherwise tagging would bring the old client back.
        old_label = client_label(current.client, issue.project_id)
        if old_label is not None:
            IssueLabel.objects.filter(issue_id=issue.id, label=old_label).delete()
    if client is None:
        if current is not None:
            current.delete()
    elif current is None:
        IssueClient.objects.create(
            issue=issue, client=client, project_id=issue.project_id, workspace_id=issue.workspace_id
        )
    elif current.client_id != client.id:
        current.client = client
        current.save(update_fields=["client", "updated_at"])
    if client is not None and apply_label:
        label = client_label(client, issue.project_id)
        if label is not None and not IssueLabel.objects.filter(issue_id=issue.id, label=label).exists():
            IssueLabel.objects.create(
                issue_id=issue.id, label=label, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
    return resync_issue_client(issue)


def adopt_labelled_cards(client, label):
    """When a label is linked to a client, the cards already carrying it (and no client yet) become the client's.

    This is how a board organized by labels today (like MAN) moves to clients: link each label once.
    Cards with labels of two different clients are left alone.
    """
    from plane.db.models import ClientLabel, Issue, IssueClient, IssueLabel

    other_labels = ClientLabel.objects.exclude(client=client).values("label_id")
    with_other = IssueLabel.objects.filter(label_id__in=other_labels).values("issue_id")
    cards = (
        Issue.objects.filter(id__in=IssueLabel.objects.filter(label=label).values("issue_id"))
        .exclude(id__in=IssueClient.objects.values("issue_id"))
        .exclude(id__in=with_other)
    )
    adopted = 0
    for issue in cards:
        set_issue_client(issue, client, apply_label=False)
        adopted += 1
    return adopted


def client_from_labels(issue):
    """A card without a client that receives a client's label gets that client (the team's tagging habit)."""
    from plane.db.models import ClientLabel, IssueClient, IssueLabel

    if IssueClient.objects.filter(issue_id=issue.id).exists():
        return None
    label_ids = IssueLabel.objects.filter(issue_id=issue.id).values("label_id")
    client_ids = set(ClientLabel.objects.filter(label_id__in=label_ids).values_list("client_id", flat=True))
    if len(client_ids) != 1:
        return None
    from plane.db.models import Client

    client = Client.objects.filter(pk=client_ids.pop()).first()
    if client is not None:
        set_issue_client(issue, client, apply_label=False)
    return client


@transaction.atomic
def resync_issue_client(issue, on=None):
    """After a work item changes client (its labels changed): the debit follows it.

    The open debit goes back to the old package and the approved estimate is debited from the new one.
    """
    from plane.db.models import IssueWorkKind

    if work_kind(issue) in (IssueWorkKind.MAINTENANCE, IssueWorkKind.INTERNAL):
        return None
    target = contract_for_issue(issue, on)
    for debit in list(open_debits(issue)):
        if target is None or debit.contract_id != target.id:
            reverse_debit(debit, note="O cliente da tarefa mudou: horas devolvidas a este pacote", on=on)
    if target is not None:
        for budget in approved_budgets(issue):
            debit_for_estimate(issue, budget.estimated_hours, budget.approved_by_email or "", on=on, budget=budget)
    return open_debit(issue)


class ProjectMoveBlocked(Exception):
    """A project cannot change client: nothing was changed and the message says why (shown to the user)."""


def hours_to_follow(project_ids, client):
    """Open debits of another client that must follow the projects when they become ``client``'s.

    Only work items that take their client from the project (no ``IssueClient``) and are not maintenance
    or internal work. Debits already on a contract of ``client`` stay put, so a project that leaves a client
    and comes back to it changes nothing. Debits reversed before (by hand, a courtesy) are not open and
    are never charged again.
    """
    from plane.db.models import HourLedgerEntry, IssueClient, IssueWorkKind

    if not project_ids:
        return HourLedgerEntry.objects.none()
    not_billable = IssueWorkKind.objects.filter(kind__in=(IssueWorkKind.MAINTENANCE, IssueWorkKind.INTERNAL)).values(
        "issue_id"
    )
    return (
        HourLedgerEntry.objects.filter(
            kind=HourLedgerEntry.DEBIT, reversals__isnull=True, issue__project_id__in=list(project_ids)
        )
        .exclude(contract__client_id=client.id)
        .exclude(issue_id__in=IssueClient.objects.values("issue_id"))
        .exclude(issue_id__in=not_billable)
        .order_by("created_at")
    )


def _estimate_of(debit):
    """Hours the debit stands for: its approved estimate or, for a debit without one, what it consumed
    plus the excess still recorded for it."""
    from plane.db.models import HourLedgerEntry

    if debit.budget is not None:
        return debit.budget.estimated_hours
    excess = (
        HourLedgerEntry.objects.filter(
            contract_id=debit.contract_id, kind=HourLedgerEntry.EXCESS, issue_id=debit.issue_id, budget__isnull=True
        ).aggregate(total=Sum("hours"))["total"]
        or ZERO
    )
    return -debit.hours + excess


@transaction.atomic
def move_project_hours(project_ids, client, on=None):
    """The projects became ``client``'s: the open debits of their work items move to its package (MAN-408).

    Must run in the same transaction that links the projects to ``client`` (the new debit finds the
    contract through the project). For each debit of another client:

    - the old package gets a reversal: the hours go back only to lots still valid; what was taken from a
      lot already expired, or from a contract no longer active, is lost (business decision of 21/12/2026);
    - the new package is debited the same estimate, from its lots that expire first (excess as usual).

    Without an active contract on ``client`` nothing can receive the hours: raises ``ProjectMoveBlocked``
    and the caller's transaction rolls back. Returns ``[(old_debit, reversal, new_debit), ...]``.
    """
    from plane.db.models import ClientContract, HourLedgerEntry

    on = on or today()
    pending = list(hours_to_follow(project_ids, client).values_list("pk", "contract_id"))
    if not pending:
        return []
    target = active_contract(client, on)
    if target is None:
        raise ProjectMoveBlocked(
            f"O cliente {client.name} não tem contrato ativo. Os chamados deste projeto têm horas debitadas "
            "de outro cliente, que precisam passar para o pacote do novo: cadastre o contrato do cliente "
            "antes de trocar o projeto. Nada foi alterado."
        )
    # Every package involved is locked up front, always in the same order: two moves in opposite
    # directions wait for each other instead of deadlocking halfway.
    contract_ids = sorted({str(contract_id) for _, contract_id in pending} | {str(target.id)})
    list(ClientContract.objects.select_for_update().filter(pk__in=contract_ids).order_by("pk").values_list("pk"))
    moved = []
    for pk, _ in pending:
        debit = HourLedgerEntry.objects.select_for_update().filter(pk=pk).first()
        if debit is None or debit.reversals.exists():
            # Reversed by someone else while this move waited for the lock.
            continue
        old = debit.contract
        in_force = old.is_active and active_contract(old.client, on) == old
        hours = _estimate_of(debit)
        if in_force:
            note = f"Projeto passou para {client.name}: horas devolvidas aos lotes ainda válidos"
        else:
            note = f"Projeto passou para {client.name}: o contrato {old.name} não está ativo, as horas não voltam"
        reversal = reverse_debit(debit, note=note, on=on, restore=in_force)
        new_debit = debit_for_estimate(
            debit.issue,
            hours,
            debit.approved_by_email or "",
            on=on,
            budget=debit.budget,
            note_suffix=f" (projeto vindo de {old.client.name})",
        )
        if new_debit is None:
            # Never leave the hours reversed on one side and not charged on the other.
            raise ProjectMoveBlocked(
                f"Não foi possível debitar o chamado {debit.issue_id} no pacote de {client.name}. Nada foi alterado."
            )
        moved.append((debit, reversal, new_debit))
    return moved


def portal_package(project_id, email):
    """Package numbers for the public portal, only for a contact registered on the client.

    On a board shared by several clients the requester's e-mail tells which client (and package) is theirs.
    """
    client = client_for_contact(project_id, email)
    if client is None:
        return None
    contract = active_contract(client)
    if contract is None:
        return None
    refresh_contract(contract)
    summary = package_summary(contract)
    return {
        "client_name": client.name,
        "available": summary["available"],
        "hours_per_month": summary["hours_per_month"],
        "accumulation_months": summary["accumulation_months"],
        "next_expiring": summary["next_expiring"],
    }
