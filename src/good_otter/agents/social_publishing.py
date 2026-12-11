"""Publish boundary. This module does not call a social network."""

from good_otter.agents.base import Boundary
from good_otter.pipeline.results import StageContext, StageResult, reject_publish_completion


class SocialPublishingAgent(Boundary):
    name = "social_publishing"

    def run(self, ctx: StageContext) -> StageResult:
        result = super().run(ctx)
        reject_publish_completion(result)
        return result
