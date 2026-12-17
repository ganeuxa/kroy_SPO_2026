"""Оплата заказа (FR-09, NFR-09) через тестовый платёжный сервис.

Номер карты на наш сервер не приходит: покупатель вводит его на странице сервиса
(confirmation_url), а сервис присылает только результат. В тестовом режиме роль
уведомления играет POST /api/test-provider/payments/{provider_payment_id}.
"""

import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import yookassa
from app.config import settings
from app.db import get_db
from app.models import Order, Payment, User
from app.order_service import cancel_order, get_order, is_expired, payment_out
from app.schemas import ErrorOut, PaymentOut, TestProviderResultIn
from app.security import get_current_user
from app.payment_service import EXPIRED, not_payable, process_notification

router = APIRouter(tags=["payments"])
log = logging.getLogger("kroy.payments")

def _payment_by_key(db: Session, order_id: int, key: UUID) -> Payment | None:
    return db.scalar(
        select(Payment).where(Payment.order_id == order_id, Payment.idempotency_key == key)
    )


@router.post(
    "/orders/{order_id}/payments",
    response_model=PaymentOut,
    status_code=201,
    responses={200: {"model": PaymentOut}, 404: {"model": ErrorOut}, 409: {"model": ErrorOut}},
)
def create_payment(
    response: Response,
    order_id: int = Path(ge=1),
    idempotency_key: UUID = Header(alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaymentOut:
    # Блокировка заказа: фоновая отмена по сроку и второй запрос оплаты подождут
    order = get_order(db, order_id, user_id=user.id, lock=True)
    if order is None:
        raise HTTPException(status_code=404, detail="Заказ не найден")

    repeat = _payment_by_key(db, order.id, idempotency_key)
    if repeat is not None:
        log.warning("Повтор оплаты заказа %s с тем же ключом, платёж %s", order.id, repeat.id)
        response.status_code = 200
        return payment_out(repeat)

    if is_expired(order):
        cancel_order(db, order, "expired", changed_by=None, comment="Не оплачен вовремя")
        db.commit()
        raise HTTPException(status_code=409, detail=EXPIRED)
    reason = not_payable(order)
    if reason:
        raise HTTPException(status_code=409, detail=reason)

    provider_id, url = str(uuid4()), None
    if settings.payment_provider == "yookassa":
        if db.scalar(select(Payment.id).where(Payment.order_id == order.id, Payment.status == "pending")):
            raise HTTPException(409, "Оплата уже начата в другой вкладке")
        provider_id, url = yookassa.create(order, idempotency_key)
    payment = Payment(
        order_id=order.id,
        provider_payment_id=provider_id,
        confirmation_url=url,
        amount=order.total_amount,
        status="pending",
        idempotency_key=idempotency_key,
        provider=settings.payment_provider,
    )
    db.add(payment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        repeat = _payment_by_key(db, order_id, idempotency_key)
        if repeat is not None:
            response.status_code = 200
            return payment_out(repeat)
        # Частичный уникальный индекс: на заказ только один pending-платёж
        raise HTTPException(status_code=409, detail="Оплата уже начата в другой вкладке")
    db.refresh(payment)
    log.info("Платёж %s создан для заказа %s", payment.id, order.id)
    return payment_out(payment)


@router.get("/payments/{payment_id}", response_model=PaymentOut, responses={404: {"model": ErrorOut}})
def get_payment(
    payment_id: int = Path(ge=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaymentOut:
    payment = db.scalar(
        select(Payment)
        .join(Order, Order.id == Payment.order_id)
        .where(Payment.id == payment_id, Order.user_id == user.id)
    )
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден")
    if payment.provider == "yookassa" and payment.status == "pending":
        result = yookassa.verified_status(payment)
        if result:
            return process_notification(TestProviderResultIn(result=result), UUID(payment.provider_payment_id), db, provider="yookassa")
    return payment_out(payment)


@router.post(
    "/test-provider/payments/{provider_payment_id}",
    response_model=PaymentOut,
    responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}},
)
def test_provider_complete(
    data: TestProviderResultIn,
    provider_payment_id: UUID,
    db: Session = Depends(get_db),
) -> PaymentOut:
    """Эмулятор уведомления платёжного сервиса. Повторное уведомление ничего не меняет."""
    if settings.payment_provider != "test":
        raise HTTPException(status_code=404, detail="Не найдено")

    return process_notification(data, provider_payment_id, db)


@router.post("/yookassa/webhook", include_in_schema=False)
def yookassa_webhook(body: dict, db: Session = Depends(get_db)):
    if settings.payment_provider != "yookassa":
        raise HTTPException(404, "Не найдено")
    if body.get("event") not in ("payment.succeeded", "payment.canceled"):
        return {"ok": True}
    try:
        pid = UUID(body["object"]["id"])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Нет идентификатора платежа") from None
    payment = db.scalar(select(Payment).where(
        Payment.provider_payment_id == str(pid), Payment.provider == "yookassa"
    ))
    if payment and payment.status == "pending":
        result = yookassa.verified_status(payment)
        if not result:
            raise HTTPException(503, "Платёж ещё обрабатывается")
        process_notification(TestProviderResultIn(result=result), pid, db, provider="yookassa")
    return {"ok": True}
