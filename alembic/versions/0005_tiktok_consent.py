"""Store the per-video TikTok consent record. Columns have no defaults."""

from alembic import op

revision = "0005_tiktok_consent"
down_revision = "0004_video_content_hash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tiktok_consents (
            id uuid PRIMARY KEY,
            video_id uuid NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
            privacy_level text,
            allow_comment boolean,
            allow_duet boolean,
            allow_stitch boolean,
            brand_organic boolean,
            brand_content boolean,
            music_confirmation_accepted boolean,
            CONSTRAINT tiktok_consents_video_id_key UNIQUE (video_id)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tiktok_consents")
