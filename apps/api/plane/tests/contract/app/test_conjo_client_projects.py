# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""MAN-408: a project that changes client takes the open debits of its work items to the new package.

Rules (business decisions of 21/12/2026):
- the change is one atomic operation: the old package gets the reversal, the new one the debit;
- hours given back to a lot already expired (or to a contract no longer active) are lost;
- without an active contract on the new client the change is blocked and nothing changes;
- leaving a client moves no hours (they stay with whoever approved them until the project gets a new client).
"""

# Fixtures are shared with test_conjo_billing and test_conjo_mcp_board (pytest injects them by name).
# ruff: noqa: F401, F811

import datetime
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone

from plane.app.views.conjo_billing import set_client_projects
from plane.db.models import (
    Client,
    ClientContract,
    ClientProject,
    HourLedgerEntry,
    IntakePortalBudget,
    IssueClient,
    IssueWorkKind,
)
from plane.utils import conjo_billing as billing
from plane.utils.conjo_client_report import build_client_report

from .test_conjo_billing import client_, make_contract, make_issue, project
from .test_conjo_mcp_board import mcp, ws

D = Decimal
TODAY = datetime.date(2026, 9, 15)


@pytest.fixture(autouse=True)
def fixed_day():
    with (
        mock.patch("plane.utils.conjo_billing.today", return_value=TODAY),
        mock.patch("plane.bgtasks.conjo_billing_task.notify_low_balance.delay"),
    ):
        yield


@pytest.fixture
def new_client(workspace):
    """Another client with an active package: 60h available on TODAY (jul, aug, sep)."""
    client = Client.objects.create(workspace=workspace, name="Cliente novo")
    client.test_contract = make_contract(client)
    billing.ensure_monthly_credits(client.test_contract, TODAY)
    return client


@pytest.fixture
def no_contract_client(workspace):
    return Client.objects.create(workspace=workspace, name="Cliente sem pacote")


def approve(issue, hours="8"):
    return IntakePortalBudget.objects.create(
        issue=issue,
        project_id=issue.project_id,
        estimated_hours=D(hours),
        status="APPROVED",
        approved_at=timezone.now(),
    )


def charge(issue, hours="8", on=TODAY):
    budget = approve(issue, hours)
    billing.debit_for_estimate(issue, budget.estimated_hours, on=on, budget=budget)
    return budget


@pytest.fixture
def debited(client_, project):
    """Work item of the project with an approved estimate of 8h debited from the current client."""
    contract = make_contract(client_)
    billing.ensure_monthly_credits(contract, TODAY)
    issue = make_issue(project)
    budget = charge(issue)
    return {"issue": issue, "budget": budget, "contract": contract}


def entries(contract, kind):
    return HourLedgerEntry.objects.filter(contract=contract, kind=kind)


def transfer(client, project):
    assert set_client_projects(client, [str(project.id)], transfer=True) is None


def owner(project):
    return ClientProject.objects.get(project=project).client_id


def snapshot():
    """Everything the change could touch, to prove that a refused change touched nothing."""
    return (
        sorted((str(e.pk), e.kind, e.hours, e.remaining) for e in HourLedgerEntry.objects.all()),
        sorted((str(link.project_id), str(link.client_id)) for link in ClientProject.objects.all()),
    )


@pytest.mark.contract
class TestTransfer:
    def test_debit_moves_to_the_new_package(self, client_, project, new_client, debited):
        old, new = debited["contract"], new_client.test_contract
        before_old, before_new = billing.balance(old), billing.balance(new)

        transfer(new_client, project)

        assert owner(project) == new_client.id
        assert billing.balance(old) == before_old + D("8")
        assert billing.balance(new) == before_new - D("8")
        reversal = entries(old, HourLedgerEntry.REVERSAL).get(issue=debited["issue"])
        assert reversal.hours == D("8") and "Cliente novo" in reversal.note
        new_debit = billing.open_debit(debited["issue"])
        assert new_debit.contract_id == new.id and new_debit.budget_id == debited["budget"].id
        assert new_debit.hours == D("-8") and "Cliente Exemplo" in new_debit.note

    def test_through_the_api(self, session_client, workspace, project, client_, new_client, debited):
        url = f"/api/workspaces/{workspace.slug}/clients/{new_client.id}/projects/"

        refused = session_client.put(url, {"project_ids": [str(project.id)]}, format="json")
        assert refused.status_code == 400
        assert "já ligado a outro cliente" in refused.data["error"]
        assert owner(project) == client_.id

        moved = session_client.put(url, {"project_ids": [str(project.id)], "transfer": True}, format="json")
        assert moved.status_code == 200
        assert owner(project) == new_client.id
        assert billing.open_debit(debited["issue"]).contract_id == new_client.test_contract.id

    def test_through_the_mcp(self, mcp, workspace, project, client_, new_client, debited):
        message = mcp.fails("set_client_projects", **ws(workspace), client="Cliente novo", projects=["EXM"])
        assert "já ligado a outro cliente" in message

        mcp("set_client_projects", **ws(workspace), client="Cliente novo", projects=["EXM"], transfer=True)

        assert owner(project) == new_client.id
        assert billing.open_debit(debited["issue"]).contract_id == new_client.test_contract.id

    def test_reports_of_both_clients_agree(self, client_, project, new_client, debited):
        start, end = TODAY.replace(day=1), datetime.date(2026, 9, 30)
        transfer(new_client, project)

        new_report = build_client_report(new_client, start, end, [project.id])
        old_report = build_client_report(client_, start, end, [project.id])

        # The new client sees the item with its estimate, and the hours in its package.
        assert new_report["totals"]["items"] == 1
        assert D(new_report["package"]["used_in_period"]) == D("8")
        # The old one no longer has the item, and its package nets the debit with the reversal.
        assert old_report["totals"]["items"] == 0
        assert D(old_report["package"]["used_in_period"]) == 0

    def test_excess_follows_the_hours(self, client_, project, new_client):
        small = make_contract(client_, starts_on=datetime.date(2026, 9, 1), hours="5")
        issue = make_issue(project)
        charge(issue, "8")
        assert entries(small, HourLedgerEntry.EXCESS).get().hours == D("3")

        transfer(new_client, project)

        # The old package gets its 5h back and no longer carries the excess; the new one had room for all 8h.
        assert billing.balance(small) == D("5")
        assert not entries(small, HourLedgerEntry.EXCESS).filter(hours__gt=0).exists()
        assert billing.open_debit(issue).hours == D("-8")
        assert not entries(new_client.test_contract, HourLedgerEntry.EXCESS).exists()

    def test_failure_changes_nothing(self, client_, project, new_client, debited):
        before = snapshot()
        with mock.patch("plane.utils.conjo_billing.debit_for_estimate", side_effect=RuntimeError):
            with pytest.raises(RuntimeError):
                set_client_projects(new_client, [str(project.id)], transfer=True)
        assert snapshot() == before
        assert owner(project) == client_.id


@pytest.mark.contract
class TestExpiredHoursAreLost:
    def test_part_of_the_debit_came_from_an_expired_lot(self, client_, project, new_client):
        # Lots valid for 2 months: July's expired on Aug 31, August's is valid until Sep 30.
        old = make_contract(client_, months=2)
        issue = make_issue(project, "Aprovado em agosto")
        charge(issue, "30", on=datetime.date(2026, 8, 10))  # 20h of July + 10h of August
        billing.refresh_contract(old, TODAY)
        before_old, before_new = billing.balance(old), billing.balance(new_client.test_contract)

        transfer(new_client, project)

        # Only the 10h of August come back; the 20h of July are lost. The new client pays the whole estimate.
        assert entries(old, HourLedgerEntry.REVERSAL).get().hours == D("10")
        assert billing.balance(old) == before_old + D("10")
        assert billing.balance(new_client.test_contract) == before_new - D("30")
        assert billing.open_debit(issue).contract_id == new_client.test_contract.id

    def test_all_lots_expired(self, client_, project, new_client):
        old = make_contract(client_, months=1)
        issue = make_issue(project, "Entregue em julho")
        charge(issue, "10", on=datetime.date(2026, 7, 10))
        billing.refresh_contract(old, TODAY)
        before_old = billing.balance(old)

        transfer(new_client, project)

        assert entries(old, HourLedgerEntry.REVERSAL).get().hours == D("0")
        assert billing.balance(old) == before_old
        assert billing.balance(new_client.test_contract) == D("50")

    def test_debit_of_a_closed_contract(self, client_, project, new_client, debited):
        replacement = make_contract(client_, starts_on=datetime.date(2026, 9, 1))
        billing.close_contract(debited["contract"], replaced_by=replacement, on=TODAY)
        before_replacement = billing.balance(replacement)

        transfer(new_client, project)

        # The hours do not come back to the closed contract, nor migrate to the one that replaced it.
        reversal = entries(debited["contract"], HourLedgerEntry.REVERSAL).get()
        assert reversal.hours == D("0") and "não está ativo" in reversal.note
        assert billing.balance(debited["contract"]) == D("0")
        assert billing.balance(replacement) == before_replacement
        assert billing.open_debit(debited["issue"]).contract_id == new_client.test_contract.id


@pytest.mark.contract
class TestBlockedWithoutContract:
    def test_transfer_is_refused_and_nothing_changes(self, client_, project, no_contract_client, debited):
        before = snapshot()

        error = set_client_projects(no_contract_client, [str(project.id)], transfer=True)

        assert "não tem contrato ativo" in error
        assert snapshot() == before
        assert owner(project) == client_.id

    def test_inactive_contract_counts_as_none(self, client_, project, new_client, debited):
        ClientContract.objects.filter(pk=new_client.test_contract.pk).update(is_active=False)
        error = set_client_projects(new_client, [str(project.id)], transfer=True)
        assert "não tem contrato ativo" in error
        assert owner(project) == client_.id

    def test_in_two_steps_too(self, client_, project, no_contract_client, debited):
        assert set_client_projects(client_, []) is None
        before = snapshot()

        error = set_client_projects(no_contract_client, [str(project.id)])

        assert "não tem contrato ativo" in error
        assert snapshot() == before
        assert not ClientProject.objects.filter(project=project).exists()

    def test_api_and_mcp_show_the_reason(self, session_client, mcp, workspace, project, no_contract_client, debited):
        url = f"/api/workspaces/{workspace.slug}/clients/{no_contract_client.id}/projects/"
        response = session_client.put(url, {"project_ids": [str(project.id)], "transfer": True}, format="json")
        assert response.status_code == 400 and "não tem contrato ativo" in response.data["error"]

        message = mcp.fails(
            "set_client_projects", **ws(workspace), client="Cliente sem pacote", projects=["EXM"], transfer=True
        )
        assert "não tem contrato ativo" in message

    def test_nothing_to_move_is_not_blocked(self, client_, project, no_contract_client):
        # A project without debited hours can go to a client without a package (tracking only).
        transfer(no_contract_client, project)
        assert owner(project) == no_contract_client.id


@pytest.mark.contract
class TestRoundTrips:
    def test_there_and_back(self, client_, project, new_client, debited):
        old, new = debited["contract"], new_client.test_contract
        before_old, before_new = billing.balance(old), billing.balance(new)

        transfer(new_client, project)
        transfer(client_, project)

        assert billing.balance(old) == before_old
        assert billing.balance(new) == before_new
        assert billing.open_debit(debited["issue"]).contract_id == old.id
        assert entries(new, HourLedgerEntry.DEBIT).count() == 1
        assert entries(new, HourLedgerEntry.REVERSAL).count() == 1
        assert HourLedgerEntry.objects.filter(issue=debited["issue"], kind=HourLedgerEntry.DEBIT).count() == 3

    def test_leaving_keeps_the_hours_with_the_old_client(self, client_, project, debited):
        before = snapshot()
        assert set_client_projects(client_, []) is None
        assert billing.open_debit(debited["issue"]).contract_id == debited["contract"].id
        assert snapshot()[0] == before[0]

    def test_coming_back_months_later_changes_nothing(self, client_, project, debited):
        assert set_client_projects(client_, []) is None
        later = datetime.date(2027, 3, 10)
        with mock.patch("plane.utils.conjo_billing.today", return_value=later):
            count = HourLedgerEntry.objects.filter(kind__in=["debit", "reversal"]).count()
            assert set_client_projects(client_, [str(project.id)]) is None
            assert HourLedgerEntry.objects.filter(kind__in=["debit", "reversal"]).count() == count
        assert billing.open_debit(debited["issue"]).contract_id == debited["contract"].id

    def test_two_steps_move_on_the_link(self, client_, project, new_client, debited):
        before_old = billing.balance(debited["contract"])
        assert set_client_projects(client_, []) is None
        assert set_client_projects(new_client, [str(project.id)]) is None
        assert billing.balance(debited["contract"]) == before_old + D("8")
        assert billing.open_debit(debited["issue"]).contract_id == new_client.test_contract.id

    def test_saving_the_same_projects_changes_nothing(self, client_, project, debited):
        count = HourLedgerEntry.objects.count()
        assert set_client_projects(client_, [str(project.id)]) is None
        assert HourLedgerEntry.objects.count() == count


@pytest.mark.contract
class TestProjectWithSeveralItems:
    def test_only_open_debits_of_the_project_client_move(self, workspace, client_, project, new_client):
        old = make_contract(client_)
        billing.ensure_monthly_credits(old, TODAY)
        single = make_issue(project, "Um orçamento")
        charge(single, "8")
        double = make_issue(project, "Dois orçamentos")
        first, second = charge(double, "3"), charge(double, "5")
        never_charged = approve(double, "7")
        courtesy = make_issue(project, "Cortesia")
        charge(courtesy, "4")
        billing.reverse_debit(billing.open_debit(courtesy), note="Cortesia", on=TODAY)
        maintenance = make_issue(project, "Manutenção")
        IssueWorkKind.objects.create(issue=maintenance, project_id=project.id, kind=IssueWorkKind.MAINTENANCE)
        approve(maintenance, "6")
        legacy = make_issue(project, "Débito antigo sem orçamento")
        billing.debit_for_estimate(legacy, D("2"), on=TODAY)
        other = Client.objects.create(workspace=workspace, name="Cliente do card")
        other_contract = make_contract(other)
        own_client = make_issue(project, "Chamado com cliente próprio")
        IssueClient.objects.create(issue=own_client, client=other, project_id=project.id, workspace_id=workspace.id)
        charge(own_client, "2")
        before_old, before_new = billing.balance(old), billing.balance(new_client.test_contract)
        before_other = billing.balance(other_contract)

        transfer(new_client, project)

        moved = D("8") + D("3") + D("5") + D("2")
        assert billing.balance(old) == before_old + moved
        assert billing.balance(new_client.test_contract) == before_new - moved
        assert {d.budget_id for d in billing.open_debits(double)} == {first.id, second.id}
        assert all(d.contract_id == new_client.test_contract.id for d in billing.open_debits(double))
        assert billing.open_debit(single).contract_id == new_client.test_contract.id
        assert billing.open_debit(legacy).contract_id == new_client.test_contract.id
        assert billing.open_debit(legacy).hours == D("-2")
        # Never charged, reversed by hand, maintenance and items with their own client stay as they were.
        assert not HourLedgerEntry.objects.filter(budget=never_charged).exists()
        assert billing.open_debit(courtesy) is None
        assert billing.open_debit(maintenance) is None
        assert billing.open_debit(own_client).contract_id == other_contract.id
        assert billing.balance(other_contract) == before_other
