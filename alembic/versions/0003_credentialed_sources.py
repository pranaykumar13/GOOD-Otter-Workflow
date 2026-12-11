"""Store the Product Hunt commercial-use flag and enable GitHub repository search."""

from alembic import op

revision = "0003_credentialed_sources"
down_revision = "0002_source_adapters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE pipeline_settings
        ADD COLUMN IF NOT EXISTS product_hunt_commercial_use boolean NOT NULL DEFAULT false
        """
    )
    op.execute(
        """
        UPDATE source_adapters
        SET enabled = true
        WHERE id = 'github_search_recent'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE source_adapters
        SET enabled = false
        WHERE id = 'github_search_recent'
        """
    )
    op.execute(
        "ALTER TABLE pipeline_settings DROP COLUMN IF EXISTS product_hunt_commercial_use"
    )
