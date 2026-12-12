import copy
from decimal import Decimal
import unittest
from rad.risk import number, positive, evaluate, Rejected
from fakes import FakeBroker, ORDER


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.s = FakeBroker(clock=lambda: 100).snapshot()

    def test_valid_buy_sell_exact_cash_and_round_up(self):
        r = evaluate(ORDER, self.s, '1', Decimal(100))
        self.assertEqual(r['debit_nzd'], '402.00')
        self.assertEqual(r['native_cash_after'], '299.00')
        order = {**ORDER, 'side': 'SELL'}
        self.assertEqual(evaluate(order, self.s, '1', Decimal(100))['debit_nzd'], '2.00')
        self.s['cash']['USD']['settled'] = '201'
        self.assertEqual(evaluate(ORDER, self.s, '1', Decimal(100))['native_cash_after'], '0.00')
        self.s['cash']['USD']['settled'] = '500'
        self.assertEqual(evaluate(ORDER, self.s, '1.001', Decimal(100))['debit'], '201.01')

    def test_invalid_numbers(self):
        for value in ['NaN', 'Infinity', '-Infinity', 'abc', None, '1e16', True]:
            with self.subTest(value=value), self.assertRaises(Rejected):
                number(value)
        for value in ['0', '-1']:
            with self.assertRaises(Rejected): positive(value)
        self.assertEqual(number('-0.5'), Decimal('-.5'))

    def test_policy_rejections(self):
        cases = [
            ({'authenticated': False}, {}, '1'),
            ({'timestamp': '84'}, {}, '1'), ({'timestamp': '101'}, {}, '1'),
            ({'open_orders': [{'id': '1'}]}, {}, '1'),
            ({}, {'side': 'SHORT'}, '1'), ({}, {'quantity': '1.5'}, '1'),
            ({}, {'quantity': '1000001'}, '1'), ({}, {'tif': 'IOC'}, '1'),
            ({}, {'conid': '404'}, '1'),
            ({'contracts': {'100': {'sec_type': 'OPT'}}}, {}, '1'),
            ({'cash': {'NZD': self.s['cash']['NZD']}}, {}, '1'),
            ({'cash': {**self.s['cash'], 'EUR': {'settled': '-1', 'balance': '1', 'fx_nzd': '2'}}}, {}, '1'),
            ({}, {'quantity': '11', 'side': 'SELL'}, '1'),
            ({'max_order_nzd': '399'}, {}, '1'),
            ({}, {'quantity': '6'}, '1'),
        ]
        for changes, order, fee in cases:
            with self.subTest(changes=changes, order=order), self.assertRaises(Rejected):
                evaluate({**ORDER, **order}, {**self.s, **changes}, fee, Decimal(100))

    def test_unsettled_proceeds_and_missing_holdings_cannot_fund(self):
        self.s['cash']['USD'].update(settled='0', balance='500')
        with self.assertRaises(Rejected): evaluate(ORDER,self.s,'1',Decimal(100))
        self.s['positions']={}
        with self.assertRaises(Rejected): evaluate({**ORDER,'side':'SELL'},self.s,'1',Decimal(100))

    def test_total_nzd_guard_rounding_boundary(self):
        self.s['cash']={'USD':{'settled':'201','balance':'201','fx_nzd':'1.000001'}}
        # Native cash covers 201 exactly, NZD rounded debit exceeds its exact value.
        with self.assertRaises(Rejected): evaluate(ORDER,self.s,'1',Decimal(100))


if __name__ == '__main__': unittest.main()
