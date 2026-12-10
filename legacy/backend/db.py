import os
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import create_engine, String, Integer, Text, JSON, ForeignKey, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
STORAGE = Path(os.getenv('STORAGE_DIR', str(ROOT / 'storage'))).resolve()
STORAGE.mkdir(parents=True, exist_ok=True)
engine = create_engine(os.getenv('DATABASE_URL', 'sqlite:///' + (STORAGE / 'app.db').as_posix()),
                       connect_args={'check_same_thread': False, 'timeout': 30})


@event.listens_for(engine, 'connect')
def configure_sqlite(connection, _):
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA journal_mode=WAL')


Session = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


class Report(Base):
    __tablename__ = 'reports'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    organization: Mapped[str] = mapped_column(String)
    project: Mapped[str] = mapped_column(String)
    month: Mapped[int] = mapped_column(Integer)
    year: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String, default=now)
    status: Mapped[str] = mapped_column(String, default='draft')
    mode: Mapped[str] = mapped_column(String, default='mock')
    criteria: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    extraction_details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    monthly_plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    batch_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    batch_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed: Mapped[bool] = mapped_column(default=False)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    document_checks: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class File(Base):
    __tablename__ = 'files'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    report_id: Mapped[str] = mapped_column(ForeignKey('reports.id'), index=True)
    kind: Mapped[str] = mapped_column(String)
    original_name: Mapped[str] = mapped_column(String)
    file_path: Mapped[str] = mapped_column(String, unique=True)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String)
    declared_type: Mapped[str] = mapped_column(String, default='extended')
    status: Mapped[str] = mapped_column(String, default='pending')
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)


def initialize_database():
    """Additive SQLite migration; retain existing checks, files and annual plans.

    Legacy reports intentionally get no monthly plan / batch result. They must
    remain review rather than inherit the old, incorrect annual comparisons.
    """
    Base.metadata.create_all(engine)
    additions = {
        'reports': {'extraction_details': 'JSON', 'monthly_plan': 'JSON',
                    'batch_result': 'JSON', 'batch_error': 'TEXT'},
        'files': {'sha256': 'VARCHAR(64)'},
    }
    with engine.begin() as connection:
        for table, fields in additions.items():
            existing = {c['name'] for c in inspect(connection).get_columns(table)}
            for name, sql_type in fields.items():
                if name not in existing:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {sql_type}'))
