"""Platform publish adapters. A post is published only after the provider confirms it."""

from good_otter.publish.instagram import publish_instagram
from good_otter.publish.youtube import publish_youtube

__all__ = ["publish_instagram", "publish_youtube"]
