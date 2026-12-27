"""Store account-independent registry options."""
from alembic import op
import sqlalchemy as sa
revision="b3c08d532a11"
down_revision="eeff289561f1"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table("profile_options",sa.Column("key",sa.String(32),primary_key=True),sa.Column("value",sa.JSON(),nullable=False))

def downgrade():
    op.drop_table("profile_options")
