"""English name and machine name (folder name) for projects."""
import re

from alembic import op
import sqlalchemy as sa

revision = "0018_project_machine_name"
down_revision = "0017_attempt_execution"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("name_en", sa.String(200), nullable=False, server_default=""))
    op.add_column("projects", sa.Column("machine_name", sa.String(80), nullable=True))
    conn = op.get_bind()
    used = set()
    for pid, name in conn.execute(sa.text("select id, name from projects order by created_at")).all():
        english = name if name.isascii() else ""
        base = re.sub(r"[^a-z0-9]+", "-", english.lower()).strip("-")[:70] or f"project-{str(pid)[:8]}"
        slug, n = base, 2
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        conn.execute(sa.text("update projects set name_en=:e, machine_name=:m where id=:i"), {"e": english, "m": slug, "i": pid})
    op.alter_column("projects", "machine_name", nullable=False)
    op.create_unique_constraint("uq_projects_machine_name", "projects", ["machine_name"])


def downgrade():
    op.drop_constraint("uq_projects_machine_name", "projects")
    op.drop_column("projects", "machine_name")
    op.drop_column("projects", "name_en")
