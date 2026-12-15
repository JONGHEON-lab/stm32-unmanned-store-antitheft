"""A customer basket whose scanned items remain bound to their removal events."""

from dataclasses import dataclass, replace

from payment import PaymentRequest, PaymentState
from product_store import Product


@dataclass(frozen=True)
class BasketLine:
    channel: int
    event_id: str
    product: Product
    quantity: int


class Basket:
    def __init__(self) -> None:
        self.lines: dict[int, BasketLine] = {}

    @property
    def total(self) -> int:
        return sum(line.product.price_won * line.quantity for line in self.lines.values())

    def add(self, barcode: str, products: dict[int, Product], states: dict[int, PaymentState]) -> None:
        matches = [channel for channel, product in sorted(products.items()) if product.barcode == barcode]
        if not matches:
            raise ValueError("등록되지 않은 바코드입니다. 관리자에게 문의하세요.")
        for channel in matches:
            state = states.get(channel)
            if state is None or state.state != "PENDING":
                continue
            line = self.lines.get(channel)
            if line is not None and (line.event_id != state.event_id or line.product != products[channel]):
                raise ValueError("상품 상태가 바뀌었습니다. 해당 상품을 장바구니에서 빼고 다시 스캔하세요.")
            quantity = line.quantity if line is not None else 0
            if quantity < state.due:
                self.lines[channel] = BasketLine(channel, state.event_id, products[channel], quantity + 1)
                return
        raise ValueError("추가할 미정산 수량이 없습니다. 상품을 꺼낸 뒤 무게가 안정되면 다시 스캔하세요.")

    def remove_one(self, barcode: str) -> None:
        for channel, line in reversed(tuple(self.lines.items())):
            if line.product.barcode == barcode:
                if line.quantity == 1:
                    del self.lines[channel]
                else:
                    self.lines[channel] = replace(line, quantity=line.quantity - 1)
                return

    def validate(self, products: dict[int, Product], states: dict[int, PaymentState]) -> None:
        if not self.lines:
            raise ValueError("상품을 먼저 스캔하세요.")
        for channel, line in self.lines.items():
            state = states.get(channel)
            if (products.get(channel) != line.product or state is None or state.state != "PENDING"
                    or state.event_id != line.event_id or not 1 <= line.quantity <= state.due):
                raise ValueError(f"{line.product.name}의 무게·수량을 확인해 주세요. 반환했거나 시간이 초과됐다면 관리자에게 문의하세요.")

    def requests(self, products: dict[int, Product], states: dict[int, PaymentState]) -> tuple[PaymentRequest, ...]:
        self.validate(products, states)
        return tuple(PaymentRequest.for_product(states[channel], line.product, line.quantity)
                     for channel, line in sorted(self.lines.items()))
