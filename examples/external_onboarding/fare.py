"""City pass offers half fare for a child. The handoff currently loses age."""
import json


def collect(request):
    return {"units": request["units"]}


def bill(ticket):
    unit_price = 4 if ticket.get("age", 18) >= 12 else 2
    return {"fare": unit_price * ticket["units"]}


if __name__ == "__main__":
    print(json.dumps([bill(collect({"units": 3, "age": age}))["fare"] for age in (11, 12, 40)]))
