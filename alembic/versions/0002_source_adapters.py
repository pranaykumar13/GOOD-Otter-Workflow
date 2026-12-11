"""Register public feed adapters and leave credentialed sources disabled."""

from alembic import op

from good_otter.sources.catalog import CATALOG, seed_source_adapters

revision = "0002_source_adapters"
down_revision = "0001_infrastructure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    seed_source_adapters(op.get_bind())


def downgrade() -> None:
    ids = ", ".join(f"'{spec.id}'" for spec in CATALOG)
    op.execute(f"DELETE FROM source_items WHERE adapter_id IN ({ids})")
    op.execute(f"DELETE FROM source_adapters WHERE id IN ({ids})")
