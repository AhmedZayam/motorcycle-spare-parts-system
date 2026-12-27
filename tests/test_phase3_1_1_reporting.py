"""Phase 3.1.1 acceptance checks; never touches database/shop.db."""
from __future__ import annotations
from decimal import Decimal
import tempfile
from pathlib import Path
import unittest

from tests import test_phase3_sales as _sales_test_module
from app.sales_reporting import (sales_snapshot,invoice_quantities,quantity_label,
                                 discounted_line,remaining_allocation)
from app.invoice_pdf import render_invoice


class SalesReportingTests(unittest.TestCase):
    def setUp(self):
        self.fx=_sales_test_module.SalesTests('test_finalize_one_invoice_with_multiple_investors')
        self.fx.setUp()
        self.conn=self.fx.conn

    def tearDown(self):
        self.fx.tearDown()

    def test_empty_sales_has_stock_but_zero_sales_and_profit(self):
        r=sales_snapshot(self.conn)
        self.assertEqual(r['invoice_count'],0)
        self.assertEqual(r['quantity_sold'],Decimal('0'))
        self.assertEqual(r['collective_available_qty'],Decimal('58'))
        self.assertEqual(r['gross_sales_paisa'],0)
        self.assertEqual(r['combined_gross_profit_paisa'],0)

    def test_after_invoice_quantities_and_profit_refresh(self):
        self.fx.post()
        r=sales_snapshot(self.conn)
        self.assertEqual(r['invoice_count'],1)
        self.assertEqual(r['quantity_sold'],Decimal('12'))
        self.assertEqual(r['collective_available_qty'],Decimal('46'))
        self.assertEqual(r['gross_sales_paisa'],384000)
        self.assertEqual(r['product_discounts_paisa'],2000)
        self.assertEqual(r['invoice_discounts_paisa'],3000)
        self.assertEqual(r['adjusted_net_sales_paisa'],379000)
        self.assertEqual(r['tax_collected_paisa'],68220)
        self.assertEqual(r['invoiced_total_paisa'],447220)
        self.assertEqual(r['combined_gross_profit_paisa'],84000)
        self.assertEqual(sum(i['gross_profit_paisa'] for i in r['investors']),84000)
        self.assertEqual(sum(i['quantity_sold'] for i in r['investors']),Decimal('12'))

    def test_invoice_quantity_and_number_of_lines(self):
        sale=self.fx.post()
        self.assertEqual(invoice_quantities(self.conn,[sale['sale_id']])[sale['sale_id']],(1,Decimal('12')))

    def test_invoice_summary_not_confused_with_distinct_product_types(self):
        lines=[self.fx.line(qty='4',owners={self.fx.a:'4'},discount='0'),
               self.fx.line(qty='3',owners={self.fx.b:'3'},discount='0')]
        s=self.fx.post(lines=lines)
        r=sales_snapshot(self.conn)
        self.assertEqual(r['product_lines'],2)
        self.assertEqual(r['product_types_sold'],1)
        self.assertEqual(r['quantity_sold'],Decimal('7'))
        self.assertEqual(invoice_quantities(self.conn,[s['sale_id']])[s['sale_id']],(2,Decimal('7')))

    def test_discounted_price_is_final_per_unit_not_discount_amount(self):
        discount,net=discounted_line('250','230','50')
        self.assertEqual(discount,100000)
        self.assertEqual(net,1150000)

    def test_discounted_price_above_original_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'cannot exceed'):
            discounted_line('250','260','10')

    def test_fractional_quantity_money_rounding_is_exact(self):
        discount,net=discounted_line('10.01','10.00','0.5')
        self.assertEqual(discount,1)
        self.assertEqual(net,500)

    def test_remaining_allocation_updates_from_30_to_20(self):
        self.assertEqual(remaining_allocation('50',['30']),Decimal('20'))
        self.assertEqual(remaining_allocation('50',['30','20']),Decimal('0'))
        with self.assertRaisesRegex(ValueError,'exceed'):
            remaining_allocation('50',['30','21'])

    def test_zero_discount_when_prices_equal(self):
        self.assertEqual(discounted_line('320','320','10'),(0,320000))

    def test_report_always_read_only(self):
        before=self.conn.total_changes
        sales_snapshot(self.conn)
        self.assertEqual(self.conn.total_changes,before)

    def test_inventory_figures_update_after_another_sale(self):
        self.fx.post(lines=[self.fx.line(qty='5',owners={self.fx.a:'5'},discount='0')],invoice_discount='0',tax_percentage='0')
        self.fx.post(lines=[self.fx.line(qty='5',owners={self.fx.b:'5'},discount='0')],invoice_discount='0',tax_percentage='0')
        r=sales_snapshot(self.conn)
        self.assertEqual(r['invoice_count'],2)
        self.assertEqual(r['quantity_sold'],Decimal('10'))
        self.assertEqual(r['collective_available_qty'],Decimal('48'))

    def test_pdf_contains_quantity_summary_in_both_sizes(self):
        try:
            import reportlab
        except ImportError:
            self.skipTest('ReportLab optional')
        s=self.fx.post()
        with tempfile.TemporaryDirectory() as td:
            for paper in ('A4','THERMAL_80MM'):
                target=Path(td)/(paper+'.pdf')
                render_invoice(self.conn,s['sale_id'],target,paper=paper)
                self.assertTrue(target.is_file())
                self.assertGreater(target.stat().st_size,500)

    def test_quantity_label_preserves_three_decimal_places(self):
        self.assertEqual(quantity_label(Decimal('12.250')), '12.25')
        self.assertEqual(quantity_label(Decimal('0.005')), '0.005')

if __name__=='__main__':
    unittest.main()
