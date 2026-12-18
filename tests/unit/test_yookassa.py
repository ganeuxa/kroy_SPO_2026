import unittest
from unittest.mock import patch
from types import SimpleNamespace
from decimal import Decimal
from uuid import uuid4
from fastapi import HTTPException
from app import yookassa as y
from app.routers.payments import yookassa_webhook

class Sandbox(unittest.TestCase):
    def setUp(self):
        opts = patch.multiple(y.settings, payment_provider="yookassa", yookassa_shop_id="123",
                              yookassa_return_base="https://example.org", yookassa_secret_key="test_mock")
        opts.start()
        self.addCleanup(opts.stop)
        self.pid = str(uuid4())
        self.payment = SimpleNamespace(provider_payment_id=self.pid, order_id=7, amount=Decimal("10.00"), status="pending")
        self.data = dict(id=self.pid, test=True, recipient={"account_id":"123"}, metadata={"order_id":"7"},
                         amount={"currency":"RUB","value":"10.00"}, status="pending",
                         confirmation={"confirmation_url":"https://yoomoney.ru/pay"})
    def test_create(self):
        order = SimpleNamespace(id=7,total_amount=self.payment.amount)
        key = uuid4()
        with patch.object(y,"call",return_value=self.data) as call:
            self.assertEqual(y.create(order,key),(self.pid,"https://yoomoney.ru/pay"))
            args = call.call_args.kwargs
            self.assertEqual(args["payload"]["confirmation"]["return_url"],"https://example.org/orders/7")
            y.create(order,key)
            self.assertEqual(args["key"],call.call_args.kwargs["key"])
            self.data["confirmation"]["confirmation_url"]="https://example.org/"
            with self.assertRaises(HTTPException): y.create(order,key)
    def test_mismatch(self):
        for change in (dict(test=False),dict(amount={"currency":"RUB","value":"1.00"}),
                       dict(metadata={"order_id":"8"}),dict(recipient={"account_id":"124"}),dict(id=str(uuid4()))):
            with patch.object(y,"call",return_value=self.data | change):
                with self.assertRaises(HTTPException): y.verified_status(self.payment)
    def test_webhook_rechecks_status(self):
        body={"event":"payment.succeeded","object":{"id":self.pid}}
        db=SimpleNamespace(scalar=lambda _:self.payment)
        with patch.object(y,"call",return_value=self.data), patch("app.routers.payments.process_notification") as apply:
            with self.assertRaises(HTTPException): yookassa_webhook(body,db)
            apply.assert_not_called()
            self.data.update(status="canceled")
            yookassa_webhook(body,db)
            self.assertEqual(apply.call_args.args[0].result,"failed")
            self.data.update(status="succeeded",paid=True)
            yookassa_webhook(body,db)
            self.assertEqual(apply.call_args.args[0].result,"succeeded")
            self.payment.status="succeeded"
            yookassa_webhook(body,db)
            self.assertEqual(apply.call_count,2)
    def test_live_key_rejected(self):
        y.settings.yookassa_secret_key="live_mock"
        with self.assertRaises(HTTPException) as ctx: y.call()
        self.assertEqual(ctx.exception.status_code,503)

if __name__=="__main__": unittest.main()
