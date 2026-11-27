from contextlib import asynccontextmanager
from datetime import datetime
import logging
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend import database
from backend.config import ANOMALY_MODEL_PATH, MQTT_BROKER, MQTT_PORT
from backend.database import normalize_to_naive_utc
from backend.ml.alert_engine import (
    acknowledge_alert_by_id,
    build_diagnostics_payload,
    dismiss_alert_by_id,
    evaluate_and_persist_online_alerts,
    get_loaded_model_artifact,
    telemetry_rows_to_dataframe,
)
from backend.mqtt_client import get_mqtt_client
from backend.schemas.telemetry import (
    AlertResponse,
    DiagnosticsResponse,
    TelemetryCreate,
    TelemetryDaySummary,
    TelemetryResponse,
)

# Configuração de log
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Criar as tabelas no banco de dados SQLite e garantir índices temporais
database.Base.metadata.create_all(bind=database.engine)
with database.engine.begin() as conn:
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_telemetry_timestamp ON telemetry (timestamp)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_alerts_timestamp ON alerts (timestamp)"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Carrega o artefato preditivo (.pkl) em memória
    artifact = get_loaded_model_artifact(ANOMALY_MODEL_PATH)
    if artifact is not None:
        logger.info(f"Isolation Forest model loaded from {ANOMALY_MODEL_PATH}")
    else:
        logger.warning("Isolation Forest model not loaded; running with physical fallback rules.")

    # Startup: Initialize MQTT Client
    client = get_mqtt_client()
    try:
        client.connect(MQTT_BROKER, MQTT_PORT, 60)
        client.loop_start()
        logger.info("MQTT Client loop started in background.")
    except Exception as e:
        logger.error(f"Could not connect to MQTT Broker at startup: {e}")
    
    yield
    
    # Shutdown: Stop MQTT Client
    client.loop_stop()
    client.disconnect()
    logger.info("MQTT Client disconnected.")

app = FastAPI(
    title="Central de Análise Veicular Preditiva",
    description="API for validating and storing OBD-II telemetry data",
    version="0.0.1",
    lifespan=lifespan
)

@app.post("/api/v1/telemetry", response_model=TelemetryResponse)
def create_telemetry(telemetry: TelemetryCreate, db: Session = Depends(database.get_db)):
    """
    Endpoint para receber e salvar dados de telemetria.
    Preserva o timestamp de origem (ESP32 via SNTP) quando enviado no payload,
    normalizado para UTC; quando omitido, usa o horário UTC de chegada.
    """
    try:
        payload_dict = telemetry.model_dump(exclude_none=True)
        if "timestamp" in payload_dict and payload_dict["timestamp"] is not None:
            payload_dict["timestamp"] = normalize_to_naive_utc(payload_dict["timestamp"])

        db_telemetry = database.Telemetry(**payload_dict)
        db.add(db_telemetry)
        db.commit()
        db.refresh(db_telemetry)
        logger.info(f"Telemetry saved: id={db_telemetry.id}")
    except Exception as e:
        logger.error(f"Failed to save telemetry: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")

    try:
        evaluate_and_persist_online_alerts(db)
    except Exception as alert_err:
        logger.warning(f"Alert evaluation skipped after HTTP telemetry save: {alert_err}")

    return db_telemetry

@app.get("/api/v1/telemetry", response_model=List[TelemetryResponse])
def read_telemetry(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=50000),
    start_time: Optional[datetime] = Query(default=None),
    end_time: Optional[datetime] = Query(default=None),
    db: Session = Depends(database.get_db),
):
    """
    Endpoint para listar os dados de telemetria salvos, com suporte opcional a janela temporal.
    """
    try:
        query = db.query(database.Telemetry)
        if start_time is not None:
            query = query.filter(database.Telemetry.timestamp >= normalize_to_naive_utc(start_time))
        if end_time is not None:
            query = query.filter(database.Telemetry.timestamp <= normalize_to_naive_utc(end_time))

        telemetries = (
            query.order_by(database.Telemetry.timestamp.desc(), database.Telemetry.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )
        return telemetries
    except Exception as e:
        logger.error(f"Failed to read telemetry: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")


@app.get("/api/v1/telemetry/days", response_model=List[TelemetryDaySummary])
def read_telemetry_days(
    tz_offset_minutes: int = Query(default=-180, ge=-720, le=840),
    db: Session = Depends(database.get_db),
):
    """
    Lista os dias disponíveis no histórico com contagem de amostras e limites temporais.
    """
    try:
        offset_modifier = f"{tz_offset_minutes:+d} minutes"
        local_day_expr = func.date(database.Telemetry.timestamp, offset_modifier)
        rows = (
            db.query(
                local_day_expr.label("day"),
                func.count(database.Telemetry.id).label("total_count"),
                func.min(database.Telemetry.timestamp).label("first_ts"),
                func.max(database.Telemetry.timestamp).label("last_ts"),
            )
            .group_by(local_day_expr)
            .order_by(local_day_expr.desc())
            .all()
        )
        return [
            TelemetryDaySummary(
                date=row.day,
                count=row.total_count,
                first_timestamp=row.first_ts,
                last_timestamp=row.last_ts,
            )
            for row in rows
            if row.day is not None
        ]
    except Exception as e:
        logger.error(f"Failed to summarize telemetry days: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")


@app.get("/api/v1/alerts", response_model=List[AlertResponse])
def read_alerts(
    limit: int = Query(default=100, ge=1, le=5000),
    start_time: Optional[datetime] = Query(default=None),
    end_time: Optional[datetime] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    db: Session = Depends(database.get_db),
):
    """
    Lista os alertas preditivos persistidos no SQLite com suporte a filtros de janela temporal,
    severidade (`CRÍTICA`, `ALTA`, `MÉDIA`) e status (`ACTIVE`, `ACKNOWLEDGED`, `FALSE_POSITIVE`).
    """
    try:
        query = db.query(database.Alert)
        if start_time is not None:
            query = query.filter(database.Alert.timestamp >= normalize_to_naive_utc(start_time))
        if end_time is not None:
            query = query.filter(database.Alert.timestamp <= normalize_to_naive_utc(end_time))
        if severity is not None:
            query = query.filter(database.Alert.severity == severity)
        if status is not None:
            query = query.filter(database.Alert.status == status)

        alerts = (
            query.order_by(database.Alert.timestamp.desc(), database.Alert.id.desc())
            .limit(limit)
            .all()
        )
        return alerts
    except Exception as e:
        logger.error(f"Failed to read alerts: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")


@app.patch("/api/v1/alerts/{alert_id}/acknowledge", response_model=AlertResponse)
def acknowledge_alert(
    alert_id: int,
    db: Session = Depends(database.get_db),
):
    """
    Marca um alerta específico como reconhecido (`ACKNOWLEDGED`).
    """
    alert = acknowledge_alert_by_id(db, alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


@app.patch("/api/v1/alerts/{alert_id}/dismiss", response_model=AlertResponse)
def dismiss_alert(
    alert_id: int,
    db: Session = Depends(database.get_db),
):
    """
    Marca um alerta específico como falso positivo (`FALSE_POSITIVE`) para
    descarte operacional e uso em retreinamento do modelo.
    """
    alert = dismiss_alert_by_id(db, alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


@app.get("/api/v1/diagnostics", response_model=DiagnosticsResponse)
def read_diagnostics(
    limit: int = Query(default=5000, ge=1, le=50000),
    start_time: Optional[datetime] = Query(default=None),
    end_time: Optional[datetime] = Query(default=None),
    db: Session = Depends(database.get_db),
):
    """
    Executa o diagnóstico preditivo completo (limpeza CRISP-DM, inferência Isolation Forest
    e alertas com debounce >= 3) sobre o recorte temporal solicitado.
    """
    try:
        query = db.query(database.Telemetry)
        if start_time is not None:
            query = query.filter(database.Telemetry.timestamp >= normalize_to_naive_utc(start_time))
        if end_time is not None:
            query = query.filter(database.Telemetry.timestamp <= normalize_to_naive_utc(end_time))

        rows = (
            query.order_by(database.Telemetry.timestamp.desc(), database.Telemetry.id.desc())
            .limit(limit)
            .all()
        )
        raw_df = telemetry_rows_to_dataframe(list(reversed(rows)))
        payload = build_diagnostics_payload(raw_df, db=db)
        return payload
    except Exception as e:
        logger.error(f"Failed to run diagnostics: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")

