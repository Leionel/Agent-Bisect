"""Source-level alternatives applied only to independent copies of business.py."""

VARIANTS = ("baseline", "origin", "guard", "combined", "refuse", "withdrawn")


def patch_source(source: str, variant: str) -> str:
    """Start from the original source for every trial, including withdrawal."""
    if variant not in VARIANTS:
        raise ValueError(f"Unknown repair: {variant}")
    edits = []
    if variant in ("origin", "combined"):
        edits.append(("return _collect(state, require_revision=False)",
                      "return _collect(state, require_revision=True)"))
    if variant in ("guard", "combined", "refuse"):
        edits.append(("return _review(state, reconcile=False)",
                      "return dict(state, approved=False)" if variant == "refuse"
                      else "return _review(state, reconcile=True)"))
    for before, after in edits:
        if source.count(before) != 1:
            raise ValueError(f"Expected one unmodified policy at {before!r}")
        source = source.replace(before, after)
    return source
