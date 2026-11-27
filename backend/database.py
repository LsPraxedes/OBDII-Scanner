from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, Float, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.config import DATABASE_URL

SQLALCHEMY_DATABASE_URL = DATABASE_URL

engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def normalize_to_naive_utc(dt: datetime) -> datetime:
    """
    Normaliza um datetime (com ou sem fuso horário) para UTC ingênuo compatível com SQLite.
    """
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class Telemetry(Base):
    """
    Modelo ORM representando a tabela de telemetria no SQLite.
    """
    __tablename__ = "telemetry"

    id = Column(Integer, primary_key=True, index=True)
    rpm = Column(Float, nullable=False)
    temperature = Column(Float, nullable=False)
    speed = Column(Float, nullable=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), index=True)


class Alert(Base):
    """
    Modelo ORM representando alertas de anomalia com persistência temporal (debounce >= 3).
    """
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    telemetry_id = Column(Integer, nullable=True, index=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    severity = Column(String(20), nullable=False, index=True)
    category = Column(String(40), nullable=False, index=True)
    anomaly_type = Column(String(120), nullable=False)
    message = Column(String(500), nullable=False)
    consecutive_count = Column(Integer, nullable=False, default=3)
    anomaly_score = Column(Float, nullable=True)
    rpm = Column(Float, nullable=False)
    temperature = Column(Float, nullable=False)
    speed = Column(Float, nullable=True)
    status = Column(String(20), nullable=False, default="ACTIVE", index=True)
    acknowledged_at = Column(DateTime, nullable=True)


def get_db():
    """
    Injeção de dependência para obter a sessão do banco.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

