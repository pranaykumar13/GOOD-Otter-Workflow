"""Stage order for one daily run. Publish is listed and is not executed here."""

STAGES: tuple[str, ...] = (
    "discover",
    "select",
    "research",
    "fact_check",
    "script",
    "storyboard",
    "generate_media",
    "render",
    "captions",
    "validate",
    "publish",
    "track",
)

# The publish stage stays untouched until a later slice can confirm a post.
HELD_STAGES = frozenset({"publish"})
