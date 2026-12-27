"""Ticket ingestion. The bug drops age during handoff."""


def collect(request):
    return {"units": request["units"]}
