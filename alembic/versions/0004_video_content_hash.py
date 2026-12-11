"""Store the master video hash used by the duplicate gate."""

from alembic import op

revision = "0004_video_content_hash"
down_revision = "0003_credentialed_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE videos ADD COLUMN IF NOT EXISTS content_hash text")


def downgrade() -> None:
    op.execute("ALTER TABLE videos DROP COLUMN IF EXISTS content_hash")
