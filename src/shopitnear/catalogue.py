from sqlalchemy import select
from sqlalchemy.orm import Session

from shopitnear.models import Product


def available_products(db: Session, store_id: int) -> list[Product]:
    return list(
        db.scalars(
            select(Product)
            .where(Product.store_id == store_id, Product.available)
            .order_by(Product.name)
        )
    )
