#!/usr/bin/env bash
# Creates a tiny git repo with uncommitted changes to try flow-review on.
#   bash example/make-demo.sh /tmp/flow-review-demo
set -euo pipefail
DIR="${1:-/tmp/flow-review-demo}"
rm -rf "$DIR" && mkdir -p "$DIR" && cd "$DIR"
git init -q && git config user.email demo@example.com && git config user.name demo
mkdir -p app/api app/orders app/payments tests/payments

# ---------- before: a decline fails the order ----------
cat > app/api/checkout.py <<'EOF'
from app.orders.models import Order
from app.orders import service
from app.payments.charge import charge, PaymentError


def post_checkout(request):
    order = Order.from_cart(request.cart)
    try:
        charge(order, request.card)
    except PaymentError as err:
        service.fail(order, reason=str(err))
        return {"status": "failed", "reason": str(err)}, 402
    return {"status": order.status, "order": order.id}, 201
EOF
cat > app/payments/charge.py <<'EOF'
from app.payments.gateway import gateway


class PaymentError(Exception):
    pass


def charge(order, card):
    result = gateway.charge(card, order.total, key=order.id)
    if result.declined:
        raise PaymentError(result.code)
    order.mark_paid(result.id)
    return result
EOF
cat > app/orders/models.py <<'EOF'
class Order:
    NEW = "new"
    PAID = "paid"
    FAILED = "failed"
    STATUSES = (NEW, PAID, FAILED)

    def __init__(self, id, total, status=NEW):
        self.id = id
        self.total = total
        self.status = status

    def mark_paid(self, payment_id):
        self.payment_id = payment_id
        self.status = self.PAID
EOF
cat > app/orders/service.py <<'EOF'
def fail(order, reason):
    order.status = order.FAILED
    order.failure_reason = reason
    order.save()
EOF
git add -A && git commit -qm "Checkout: a declined card fails the order"

# ---------- after (uncommitted): retry soft declines once ----------
cat > app/payments/charge.py <<'EOF'
from dataclasses import dataclass

from app.payments.codes import is_retryable
from app.payments.gateway import gateway
from app.payments.tasks import retry_charge


class PaymentError(Exception):
    pass


@dataclass
class Declined:
    code: str
    retrying: bool


def charge(order, card, attempt=1):
    result = gateway.charge(card, order.total, key=f"{order.id}:charge")
    if not result.declined:
        order.mark_paid(result.id)
        return result
    if attempt == 1 and is_retryable(result.code):
        order.mark_pending()
        retry_charge.apply_async((order.id, card.token), countdown=600)
        return Declined(result.code, retrying=True)
    raise PaymentError(result.code)
EOF
cat > app/payments/codes.py <<'EOF'
"""Gateway decline codes worth one more try: the card is fine, the moment was not."""

RETRYABLE = {
    "insufficient_funds",
    "issuer_unavailable",
    "processing_error",
    "try_again_later",
}


def is_retryable(code):
    return code in RETRYABLE
EOF
cat > app/payments/tasks.py <<'EOF'
from app.orders.models import Order
from app.orders import service
from app.payments.cards import Card
from app.worker import task


@task
def retry_charge(order_id, card_token):
    from app.payments.charge import charge, PaymentError

    order = Order.get(order_id)
    if order.status != Order.PAYMENT_PENDING:
        return  # paid or cancelled meanwhile
    try:
        charge(order, Card.from_token(card_token), attempt=2)
    except PaymentError as err:
        service.fail(order, reason=str(err))
EOF
cat > app/orders/models.py <<'EOF'
class Order:
    NEW = "new"
    PAYMENT_PENDING = "payment_pending"
    PAID = "paid"
    FAILED = "failed"
    STATUSES = (NEW, PAYMENT_PENDING, PAID, FAILED)

    def __init__(self, id, total, status=NEW):
        self.id = id
        self.total = total
        self.status = status

    def mark_paid(self, payment_id):
        self.payment_id = payment_id
        self.status = self.PAID

    def mark_pending(self):
        self.status = self.PAYMENT_PENDING
        self.save()
EOF
cat > app/api/checkout.py <<'EOF'
from app.orders.models import Order
from app.orders import service
from app.payments.charge import charge, Declined, PaymentError


def post_checkout(request):
    order = Order.from_cart(request.cart)
    try:
        result = charge(order, request.card)
    except PaymentError as err:
        service.fail(order, reason=str(err))
        return {"status": "failed", "reason": str(err)}, 402
    if isinstance(result, Declined):
        return {"status": order.status, "order": order.id, "retry_in": 600}, 202
    return {"status": order.status, "order": order.id}, 201
EOF
cat > tests/payments/test_retry.py <<'EOF'
from app.orders.models import Order
from app.payments.charge import charge, Declined, PaymentError
import pytest


def test_soft_decline_schedules_one_retry(gateway, retry_queue, order, card):
    gateway.decline_next("insufficient_funds")
    result = charge(order, card)
    assert isinstance(result, Declined) and result.retrying
    assert order.status == Order.PAYMENT_PENDING
    assert retry_queue.countdowns == [600]


def test_hard_decline_fails_now(gateway, retry_queue, order, card):
    gateway.decline_next("stolen_card")
    with pytest.raises(PaymentError):
        charge(order, card)
    assert retry_queue.countdowns == []


def test_the_retry_uses_the_same_idempotency_key(gateway, order, card):
    gateway.decline_next("insufficient_funds")
    charge(order, card)
    charge(order, card, attempt=2)
    assert len(set(gateway.keys)) == 1
EOF
echo "demo repo ready: $DIR (uncommitted changes)"
