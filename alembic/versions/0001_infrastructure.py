"""Create the pipeline schema, pg_trgm index, niches, and default settings."""

from alembic import op

from good_otter.db.base import Base
import good_otter.db.models  # noqa: F401
from good_otter.db.seed import seed

revision = "0001_infrastructure"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    bind = op.get_bind()
    Base.metadata.create_all(bind)
    seed(bind)


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind())
