"""Records Explorer support: fielding per innings and maidens on bowling aggregates.

Adds ``scouting_field_innings`` (fielding per innings) and ``scouting_bowl_innings.maidens`` (NULL until computed; never assumed 0).
Populate existing rows with ``scripts/build_records_support.py``; new imports
fill it through the normal aggregate refresh.

Revision ID: 20261120rec1
Revises: 20261119hyb1
"""
from alembic import op

revision = "20261120rec1"
down_revision = "20261119hyb1"
branch_labels = None
depends_on = None


FIELD_DDL = [
    """CREATE TABLE IF NOT EXISTS scouting_field_innings (
        player_id varchar(36) NOT NULL, innings_id varchar(36) NOT NULL, match_id varchar(36) NOT NULL,
        innings_number smallint NOT NULL, batting_team_id varchar(36),
        catches integer NOT NULL DEFAULT 0, stumpings integer NOT NULL DEFAULT 0, run_outs integer NOT NULL DEFAULT 0,
        PRIMARY KEY (innings_id, player_id))""",
    "CREATE INDEX IF NOT EXISTS ix_sfi_match ON scouting_field_innings (match_id)",
    "CREATE INDEX IF NOT EXISTS ix_sfi_player ON scouting_field_innings (player_id)",
]


def upgrade():
    op.execute("ALTER TABLE IF EXISTS scouting_bowl_innings ADD COLUMN IF NOT EXISTS maidens integer")
    for statement in FIELD_DDL:
        op.execute(statement)


def downgrade():
    op.execute("DROP TABLE IF EXISTS scouting_field_innings")
    op.execute("ALTER TABLE IF EXISTS scouting_bowl_innings DROP COLUMN IF EXISTS maidens")
