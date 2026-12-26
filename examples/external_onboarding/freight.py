"""Freight agent. Charge five units per started kilogram."""
import json


def quote(grams):
    return 5 * (grams // 1000)


if __name__ == "__main__":
    print(json.dumps([quote(g) for g in (0, 1000, 1001, 2800)]))
