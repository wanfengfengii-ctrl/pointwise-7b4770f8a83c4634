from eligibility.decisions import find_by_application
from promises.allocation import allocate_amount
from promises.capacity import (application_outcome, session_deposits, session_spent,
                               voucher_outcomes_feasible)
from promises.obligations import create_obligation, get_obligation, list_open_obligations
from promises.queries import (available_funds, clear_application_result, get_application_result,
                              get_voucher_permit, promise_result, record_pending_application)
from promises.reservations import get_reservation, hold_obligation, hold_voucher, list_reservations
from service import RuleError, fund_scope, identifier, units


def _plan_allocation(db, session, amount, scope):
    """Concrete reservation split used for guarantee accounting.

    The authoritative split for a redemption is recomputed when the payment
    basis is issued (first actual debit); this plan only backs the balance
    guarantees and the initial basis candidate.
    """
    allocation = allocate_amount(amount, scope, available_funds(db, session))
    if allocation is None:
        allocation = allocate_amount(amount, scope,
                                      available_funds(db, session, include_vouchers=False))
    if allocation is None:
        deposits = session_deposits(db, session)
        spent = session_spent(db, session)
        known = {fund: deposits.get(fund, 0) - spent.get(fund, 0) for fund in deposits}
        allocation = allocate_amount(amount, scope, known)
    if allocation is None:
        raise RuleError(409, 'insufficient_funds')
    return allocation


def admit_promise(db, session, application_id, amount, funds):
    identifier(session)
    identifier(application_id)
    units(amount)
    scope = fund_scope(funds)
    assessment = find_by_application(db, application_id)
    if assessment is None:
        raise RuleError(422, 'assessment_required')
    if (assessment.session, assessment.amount, assessment.funds) != (session, amount, scope):
        raise RuleError(409, 'assessment_mismatch')
    previous = get_obligation(db, application_id)
    if previous is not None:
        return promise_result(previous)
    result = get_application_result(db, application_id)
    if result is not None and result['status'] == 'insufficient':
        # 明确资金不足是该申请号的最终裁决；追加资金须另用新号。
        return result

    existing = [(obligation.amount, obligation.funds)
                for obligation in list_open_obligations(db, session)]
    verdict = application_outcome(db, session, amount, scope, existing)
    if not verdict['all_feasible']:
        status = 'pending' if verdict['any_feasible'] else 'insufficient'
        return record_pending_application(db, application_id, session, status)

    obligation = create_obligation(db, assessment)
    hold_obligation(db, obligation, _plan_allocation(db, session, amount, scope))
    clear_application_result(db, application_id)
    return promise_result(obligation)


def issue_voucher(db, session, voucher_id, amount, funds):
    identifier(session)
    identifier(voucher_id)
    units(amount)
    scope = fund_scope(funds)
    previous = get_reservation(db, 'voucher', voucher_id)
    if previous is not None:
        if (previous.session, previous.amount, previous.funds) != (session, amount, scope):
            raise RuleError(409, 'voucher_conflict')
        return get_voucher_permit(db, voucher_id)
    if any(hold.kind == 'voucher' for hold in list_reservations(db, session)):
        raise RuleError(409, 'voucher_outstanding')
    deposits = session_deposits(db, session)
    if any(fund not in deposits for fund in scope):
        raise RuleError(404, 'account_not_found')
    spent = session_spent(db, session)
    # The permit itself must be fully payable from every approved fund.
    if any(deposits.get(fund, 0) - spent.get(fund, 0) < amount for fund in scope):
        raise RuleError(409, 'insufficient_voucher_funds')
    # After signing, each possible fund outcome must still honour existing
    # commitments (their splits may adapt to the outcome).
    existing = [(obligation.amount, obligation.funds)
                for obligation in list_open_obligations(db, session)]
    if not voucher_outcomes_feasible(db, session, amount, scope, existing):
        raise RuleError(409, 'insufficient_voucher_funds')
    hold_voucher(db, voucher_id, session, amount, scope)
    return get_voucher_permit(db, voucher_id)
