from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from shopitnear.models import OrderState
from shopitnear.orders import effective_status


def test_only_unconfirmed_orders_expire_at_the_window_start():
    start = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    order = SimpleNamespace(state=OrderState.REQUESTED, window=SimpleNamespace(starts_at=start))
    assert effective_status(order, start - timedelta(seconds=1)) == OrderState.REQUESTED
    assert effective_status(order, start) == OrderState.CANCELLED
    order.state = OrderState.CONFIRMED
    assert effective_status(order, start) == OrderState.CONFIRMED
