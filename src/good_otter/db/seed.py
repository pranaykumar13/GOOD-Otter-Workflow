"""Default rows created with the schema."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

NICHES: tuple[tuple[str, str], ...] = (
    ("ai", "AI"),
    ("llms_agents", "LLMs and agents"),
    ("aws_cloud", "AWS and cloud"),
    ("data_engineering", "Data engineering"),
    ("databricks_spark", "Databricks and Spark"),
    ("developer_tools", "Developer tools"),
    ("programming_frameworks", "Programming frameworks"),
    ("cybersecurity", "Cybersecurity"),
    ("robotics_emerging", "Robotics and emerging tech"),
)


def seed(connection: Connection) -> None:
    connection.execute(
        text(
            """
            INSERT INTO pipeline_settings (
                id, mode, emergency_stop, paused, timezone, local_time, frequency,
                target_duration_seconds, max_age_hours, max_posts_per_platform_per_day
            ) VALUES (
                1, 'approval', false, false, 'Asia/Kolkata', '08:00', 'daily',
                60, 168, 1
            )
            ON CONFLICT (id) DO NOTHING
            """
        )
    )
    for slug, title in NICHES:
        connection.execute(
            text(
                """
                INSERT INTO niches (slug, title, excluded)
                VALUES (:slug, :title, false)
                ON CONFLICT (slug) DO NOTHING
                """
            ),
            {"slug": slug, "title": title},
        )
