from decimal import Decimal
import pytest
from ai_service.app.rules.numeric import (duration_check, declared_duration_check, financial_checks,
    FinancialInput, FinancialRow, GroupRequest, MaterialFact, group_checks, overall)
from ai_service.app.schemas.contract import Check


@pytest.mark.parametrize('actual,minimum,status', [
    (69.64,70,'violation'), (70,70,'passed'), (70.001,70,'passed'),
    (139.999,140,'violation'), (660,660,'passed'), (659.99,660,'violation'),
    (0,0,'passed'), (0,None,'review'), (1,None,'review'), (0,70,'violation')])
def test_duration_no_rounding(actual, minimum, status):
    assert duration_check(actual, minimum).status == status


def test_fractional_deficit():
    assert '0.36' in duration_check(69.64, 70).reason


def test_declared_duration():
    assert declared_duration_check(70, 69.64).status == 'violation'
    assert declared_duration_check(70, None).status == 'review'


def checks_by_name(checks):
    return {c.name: c for c in checks}


def test_decimal_finances():
    data = FinancialInput(rows=[FinancialRow(label='A', quantity='3', unit_price='0.1', amount='0.30')],
                          declared_total='0.3', complete=True, subsidy_limit='1000', previously_paid='900', requested_amount='100.01')
    checks = checks_by_name(financial_checks(data))
    assert checks['financial_row'].status == 'passed'
    assert checks['financial_total'].status == 'passed'
    assert checks['subsidy_balance'].status == 'violation'


def test_wrong_arithmetic_and_partial_total():
    data = FinancialInput(rows=[FinancialRow(label='A', quantity='3', unit_price='10', amount='29')],
                          declared_total='28', complete=True)
    checks = checks_by_name(financial_checks(data))
    assert checks['financial_row'].status == 'violation'
    assert checks['financial_total'].status == 'violation'
    data.complete = False
    assert checks_by_name(financial_checks(data))['financial_total'].status == 'review'


def test_zero_balance_and_unknown_prior_payments():
    assert checks_by_name(financial_checks(FinancialInput(subsidy_limit='0', previously_paid='0', requested_amount='0')))['subsidy_balance'].status == 'passed'
    assert checks_by_name(financial_checks(FinancialInput(subsidy_limit='100', requested_amount='200')))['subsidy_balance'].status == 'review'


def test_duplicates_dont_count_twice():
    materials = [MaterialFact(file_path=p, sha256='a'*64, duration_sec=70, status='passed') for p in ['a.mp4','b.mp4']]
    c = checks_by_name(group_checks(GroupRequest(materials=materials, planned_count=2, planned_duration_sec=100, scope_confirmed=True)))
    assert c['duplicates'].status == 'violation'
    assert c['material_count'].actual == 1
    assert c['total_duration'].actual == 70
    assert c['total_duration'].status == 'violation'


def test_cannot_compare_month_to_year_or_failed_media():
    for scope, status in [(False, 'passed'), (True, 'error')]:
        data = GroupRequest(materials=[MaterialFact(file_path='a', duration_sec=70, status=status)],
                            planned_count=145, planned_duration_sec=21300, scope_confirmed=scope)
        c = checks_by_name(group_checks(data))
        assert c['material_count'].status == c['total_duration'].status == 'review'


def test_period_uses_publication_date():
    data = GroupRequest(materials=[MaterialFact(file_path='a', published_on='2026-11-30')],
                        period_start='2026-12-01', period_end='2026-12-31')
    assert checks_by_name(group_checks(data))['report_period'].status == 'violation'


def test_processing_failure_cannot_be_passed_or_hidden_by_violation():
    checks = [Check(name='a',status='violation',reason='x'),Check(name='b',status='error',reason='x')]
    assert overall(checks) == 'error'
    assert overall([]) == 'review'


@pytest.mark.parametrize('value', ['NaN','Infinity','-Infinity','not-a-number'])
def test_nonfinite_money_rejected(value):
    with pytest.raises(ValueError):
        financial_checks(FinancialInput(rows=[FinancialRow(label='A',amount=value)]))
