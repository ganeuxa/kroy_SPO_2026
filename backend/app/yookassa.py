"""Только тестовый магазин. Статус платежа читаем из API, а не из браузера."""
import base64
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import HTTPException
from app.config import settings

API = "https://api.yookassa.ru/v3/payments"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(path="", payload=None, key=None):
    shop = settings.yookassa_shop_id
    secret = settings.yookassa_secret_key
    if not (shop.isdigit() and secret.startswith("test_") and
            settings.yookassa_return_base.startswith("https://")):
        raise HTTPException(503, "Тестовый магазин ЮKassa не настроен")
    auth = base64.b64encode(f"{shop}:{secret}".encode()).decode()
    headers = {"Authorization": "Basic " + auth, "Content-Type": "application/json"}
    if key:
        headers["Idempotence-Key"] = str(key)
    req = Request(API + path, data=json.dumps(payload).encode() if payload else None, headers=headers)
    try:
        with build_opener(NoRedirect).open(req, timeout=8) as response:
            result = json.load(response)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (OSError, ValueError):
        raise HTTPException(502, "Не удалось связаться с ЮKassa. Повторите попытку.") from None


def validate(data, order_id, amount):
    try:
        if (data["test"] is True and data["amount"]["currency"] == "RUB"
                and Decimal(data["amount"]["value"]) == amount
                and data["metadata"]["order_id"] == str(order_id)
                and data["recipient"]["account_id"] == settings.yookassa_shop_id
                and str(UUID(data["id"])) == data["id"]):
            return
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        pass
    raise HTTPException(502, "Данные платежа ЮKassa не совпали с заказом")


def create(order, key):
    base = settings.yookassa_return_base.rstrip("/")
    data = call(payload={
        "amount": {"value": f"{order.total_amount:.2f}", "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect", "return_url": f"{base}/orders/{order.id}"},
        "description": f"Крой. Тестовый заказ №{order.id}",
        "metadata": {"order_id": str(order.id)},
    }, key=uuid5(NAMESPACE_URL, f"{base}/{order.id}/{key}"))
    validate(data, order.id, order.total_amount)
    url = (data.get("confirmation") or {}).get("confirmation_url", "")
    target = urlsplit(url)
    if data.get("status") != "pending" or target.scheme != "https" or target.hostname not in (
        "yoomoney.ru", "yookassa.ru", "checkout.yookassa.ru"
    ):
        raise HTTPException(502, "ЮKassa не вернула ссылку на оплату")
    return data["id"], url


def verified_status(payment):
    data = call("/" + str(UUID(payment.provider_payment_id)))
    validate(data, payment.order_id, payment.amount)
    if data["id"] != payment.provider_payment_id:
        raise HTTPException(502, "Неверный идентификатор платежа")
    if data.get("status") == "succeeded" and data.get("paid") is True:
        return "succeeded"
    if data.get("status") == "canceled":
        return "failed"
    return None
