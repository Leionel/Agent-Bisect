"""City pass pricing. Children below twelve pay half fare."""


def bill(ticket):
    unit_price = 4 if ticket.get("age", 18) >= 12 else 2
    return {"fare": unit_price * ticket["units"]}
