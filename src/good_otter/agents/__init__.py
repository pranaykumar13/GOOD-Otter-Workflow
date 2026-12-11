"""Service boundaries. None of them reports a successful publish."""

from good_otter.agents.analytics import AnalyticsAgent
from good_otter.agents.base import Boundary
from good_otter.agents.captions import PlatformCaptionAgent
from good_otter.agents.fact_check import FactCheckingAgent
from good_otter.agents.media_generation import MediaGenerationAgent
from good_otter.agents.niche_selection import NicheSelectionAgent
from good_otter.agents.research import ResearchAgent
from good_otter.agents.script import ScriptGenerationAgent
from good_otter.agents.social_publishing import SocialPublishingAgent
from good_otter.agents.storyboard import StoryboardAgent
from good_otter.agents.trend_discovery import TrendDiscoveryAgent
from good_otter.media.render import VideoRenderingService

__all__ = [
    "AnalyticsAgent",
    "Boundary",
    "FactCheckingAgent",
    "PlatformCaptionAgent",
    "MediaGenerationAgent",
    "NicheSelectionAgent",
    "ResearchAgent",
    "ScriptGenerationAgent",
    "SocialPublishingAgent",
    "StoryboardAgent",
    "TrendDiscoveryAgent",
    "VideoRenderingService",
    "boundaries",
]


def boundaries() -> list[Boundary]:
    return [
        TrendDiscoveryAgent(),
        NicheSelectionAgent(),
        ResearchAgent(),
        FactCheckingAgent(),
        ScriptGenerationAgent(),
        StoryboardAgent(),
        PlatformCaptionAgent(),
        MediaGenerationAgent(),
        VideoRenderingService(),
        SocialPublishingAgent(),
        AnalyticsAgent(),
    ]
