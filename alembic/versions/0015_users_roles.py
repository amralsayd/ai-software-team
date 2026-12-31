"""Users, roles and project memberships (multi-user access control)."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0015_users_roles"
down_revision = "0014_ux_review"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
ALL = ["project.view", "project.edit", "members.manage", "requirements.edit", "agents.run", "approvals.decide",
       "sprints.manage", "tasks.move", "releases.manage", "releases.approve", "skills.manage"]
ROLES = [
    ("owner", "Owner", "Full control of the project, its members and its releases.", ALL),
    ("manager", "Manager", "Runs the project day to day: everything except members and release approval.",
     [p for p in ALL if p not in ("members.manage", "releases.approve")]),
    ("analyst", "Analyst", "Shapes the product: requirements, agent analyses and their approval.",
     ["project.view", "requirements.edit", "agents.run", "approvals.decide"]),
    ("developer", "Developer", "Builds: runs development agents and moves tasks.", ["project.view", "agents.run", "tasks.move"]),
    ("viewer", "Viewer", "Reads everything, changes nothing.", ["project.view"]),
]


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("username", sa.String(80), nullable=False, unique=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(200)),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("user_type", sa.String(20), nullable=False),
        sa.Column("can_create_projects", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.String(120)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    roles = op.create_table(
        "roles",
        sa.Column("key", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("builtin", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.bulk_insert(roles, [{"key": k, "name": n, "description": d, "permissions": p, "builtin": True} for k, n, d, p in ROLES])
    op.create_table(
        "project_members",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role_key", sa.String(40), sa.ForeignKey("roles.key", ondelete="RESTRICT", onupdate="CASCADE"), nullable=False),
        sa.Column("added_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "user_id"),
    )
    op.create_index("ix_project_members_project_id", "project_members", ["project_id"])
    op.create_index("ix_project_members_user_id", "project_members", ["user_id"])


def downgrade():
    op.drop_index("ix_project_members_user_id", table_name="project_members")
    op.drop_index("ix_project_members_project_id", table_name="project_members")
    op.drop_table("project_members")
    op.drop_table("roles")
    op.drop_table("users")
