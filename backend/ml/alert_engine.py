"""
Motor de inferência preditiva e geração de alertas com persistência temporal (Semana 8 — Fase 4).

Responsabilidades:
1. Carregar e manter em cache o artefato `backend/ml/isolation_forest_model.pkl` via
   `load_model_artifact()`, com fallback gracioso caso o arquivo `.pkl` não esteja disponível.
2. Preparar o dataset via `prepare_dataset(..., include_estimated_timestamp=False)` antes de
   executar `predict_anomalies()`, evitando falsos positivos por sentinelas (`speed = 255 km/h`)
   ou derivadas espúrias em rajadas 4G.
3. Aplicar persistência temporal (debounce >= 3 leituras consecutivas) para emitir alertas:
   - `engine_stall`: motor apagado em movimento (`rpm < 300` e `2 < speed <= 220`, `CRÍTICA`);
   - `overheating`: superaquecimento do líquido de arrefecimento (`temperature > 108 °C`, `CRÍTICA`);
   - `isolation_forest`: anomalia preditiva severa (`is_anomaly == True` e `anomaly_score <= -0.06`,
     calibrado para evitar falsos alertas em direção normal mantendo 100% de detecção em falhas
     físicas sustentadas), rotulando a causa provável (`Sobre-rotação em marcha lenta`,
     `Relação RPM/velocidade incoerente`, `Variação brusca de RPM/aceleração`, `Anomalia multivariada`).
4. Persistir/atualizar alertas online no SQLite sem jamais interromper a ingestão de telemetria.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from backend.config import ANOMALY_MODEL_PATH
from backend.database import Alert, Telemetry, normalize_to_naive_utc
from backend.ml.anomaly_model import (
    DEFAULT_CONTAMINATION,
    DEFAULT_N_ESTIMATORS,
    OVERHEATING_MIN_CELSIUS,
    AnomalyModelArtifact,
    load_model_artifact,
    predict_anomalies,
)
from backend.ml.data_preparation import (
    ENGINE_OFF_MAX_RPM,
    IDLE_MAX_SPEED_KMH,
    REGIME_ENGINE_OFF,
    REGIME_IDLE,
    RPM_PER_SPEED_MIN_KMH,
    SPEED_RANGE,
    DataQualityReport,
    prepare_dataset,
)

logger = logging.getLogger(__name__)

# --- Constantes do motor de alertas e debounce ---
MIN_CONSECUTIVE_SAMPLES = 3
ONLINE_EVALUATION_WINDOW = 15
# Limiar calibrado sobre a condução normal real (vehicle_data.db):
# - Em direção normal, `contamination=0.02` produz scores rasos (-0.001 a -0.045) em arrancadas;
#   nenhuma sequência de >= 3 leituras normais permanece <= -0.06 (máximo consecutivo = 1).
# - Falhas físicas severas sustentadas (sobre-rotação em marcha lenta <= -0.13, relação
#   RPM/velocidade incoerente <= -0.072, superaquecimento <= -0.38) ultrapassam esse limiar.
ALERT_SCORE_THRESHOLD = -0.06
HIGH_SEVERITY_SCORE_THRESHOLD = -0.12

SEVERITY_CRITICAL = "CRÍTICA"
SEVERITY_HIGH = "ALTA"
SEVERITY_MEDIUM = "MÉDIA"

STATUS_ACTIVE = "ACTIVE"
STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
STATUS_FALSE_POSITIVE = "FALSE_POSITIVE"

CATEGORY_ENGINE_STALL = "engine_stall"
CATEGORY_OVERHEATING = "overheating"
CATEGORY_ISOLATION_FOREST = "isolation_forest"

CAUSE_ENGINE_STALL = "Motor apagado em movimento (Engine Stall)"
CAUSE_OVERHEATING = "Superaquecimento (> 108 °C)"
CAUSE_IDLE_OVERREV = "Sobre-rotação em marcha lenta"
CAUSE_GEAR_MISMATCH = "Relação RPM/velocidade incoerente"
CAUSE_ABRUPT_DYNAMICS = "Variação brusca de RPM/aceleração"
CAUSE_MULTIVARIATE = "Anomalia multivariada"

# Limiares físicos para rotulagem interpretável de anomalias do Isolation Forest
IDLE_OVERREV_MIN_RPM = 1800.0
GEAR_MISMATCH_HIGH_RATIO = 235.9  # P99 de rpm_per_speed da EDA (Semana 6)
GEAR_MISMATCH_LOW_RATIO = 25.0
ABRUPT_ACCEL_MS2 = 2.21  # P99 de aceleração em movimento da EDA (Semana 6)
ABRUPT_RPM_DELTA = 1200.0

# Cache em memória do artefato carregado
_CACHED_ARTIFACT: AnomalyModelArtifact | None = None
_CACHED_MODEL_PATH: Path | None = None


@dataclass
class AlertCandidate:
    """
    Representa um evento de alerta consolidado após validação de persistência temporal
    (debounce >= 3 amostras consecutivas).
    """

    telemetry_id: int | None
    timestamp: datetime
    severity: str
    category: str
    anomaly_type: str
    message: str
    consecutive_count: int
    anomaly_score: float | None
    rpm: float
    temperature: float
    speed: float | None

    def to_dict(self, alert_id: int = 0, status: str = STATUS_ACTIVE) -> dict[str, Any]:
        """Converte o candidato em dicionário compatível com `AlertResponse`."""
        return {
            "id": alert_id,
            "telemetry_id": self.telemetry_id,
            "timestamp": self.timestamp,
            "severity": self.severity,
            "category": self.category,
            "anomaly_type": self.anomaly_type,
            "message": self.message,
            "consecutive_count": self.consecutive_count,
            "anomaly_score": self.anomaly_score,
            "rpm": self.rpm,
            "temperature": self.temperature,
            "speed": self.speed,
            "status": status,
            "acknowledged_at": None,
        }


def get_loaded_model_artifact(
    model_path: Path | str = ANOMALY_MODEL_PATH,
    force_reload: bool = False,
) -> AnomalyModelArtifact | None:
    """
    Carrega `ANOMALY_MODEL_PATH` via `load_model_artifact()` com cache em memória
    e fallback gracioso (`None`) caso o arquivo `.pkl` não esteja disponível.
    """
    global _CACHED_ARTIFACT, _CACHED_MODEL_PATH
    target = Path(model_path)

    if not force_reload and _CACHED_ARTIFACT is not None and _CACHED_MODEL_PATH == target:
        return _CACHED_ARTIFACT

    try:
        artifact = load_model_artifact(target)
        _CACHED_ARTIFACT = artifact
        _CACHED_MODEL_PATH = target
        return artifact
    except (FileNotFoundError, TypeError, Exception) as exc:
        logger.warning(f"Anomaly model artifact unavailable at {target}: {exc}")
        if _CACHED_MODEL_PATH == target:
            _CACHED_ARTIFACT = None
        return None


def get_model_status(model_path: Path | str = ANOMALY_MODEL_PATH) -> dict[str, Any]:
    """
    Retorna metadados de disponibilidade e configuração do artefato `.pkl`.
    """
    target = Path(model_path)
    artifact = get_loaded_model_artifact(target)
    if artifact is None:
        return {
            "model_loaded": False,
            "model_path": str(target),
            "n_estimators": DEFAULT_N_ESTIMATORS,
            "contamination": DEFAULT_CONTAMINATION,
        }
    return {
        "model_loaded": True,
        "model_path": str(target),
        "n_estimators": int(artifact.n_estimators),
        "contamination": float(artifact.contamination),
    }


def classify_isolation_forest_cause(row: pd.Series) -> str:
    """
    Rotula a causa provável de uma amostra marcada como anômala pelo Isolation Forest:
    - `Sobre-rotação em marcha lenta`
    - `Relação RPM/velocidade incoerente`
    - `Variação brusca de RPM/aceleração`
    - `Anomalia multivariada`
    """
    rpm = float(row.get("rpm", 0.0) or 0.0)
    speed_val = row.get("speed")
    speed = float(speed_val) if speed_val is not None and pd.notna(speed_val) else 0.0
    regime = str(row.get("regime", ""))
    rpm_per_speed = row.get("rpm_per_speed")
    accel = row.get("acceleration_ms2")
    rpm_delta = row.get("rpm_delta")

    if (regime == REGIME_IDLE or speed <= IDLE_MAX_SPEED_KMH) and rpm >= IDLE_OVERREV_MIN_RPM:
        return CAUSE_IDLE_OVERREV

    if speed > RPM_PER_SPEED_MIN_KMH and rpm_per_speed is not None and pd.notna(rpm_per_speed):
        ratio = float(rpm_per_speed)
        if ratio > GEAR_MISMATCH_HIGH_RATIO or ratio < GEAR_MISMATCH_LOW_RATIO:
            return CAUSE_GEAR_MISMATCH

    accel_abs = abs(float(accel)) if accel is not None and pd.notna(accel) else 0.0
    rpm_delta_abs = abs(float(rpm_delta)) if rpm_delta is not None and pd.notna(rpm_delta) else 0.0
    if accel_abs > ABRUPT_ACCEL_MS2 or rpm_delta_abs > ABRUPT_RPM_DELTA:
        return CAUSE_ABRUPT_DYNAMICS

    return CAUSE_MULTIVARIATE


def score_prepared_telemetry(
    raw_df: pd.DataFrame,
    artifact: AnomalyModelArtifact | None = None,
    model_path: Path | str = ANOMALY_MODEL_PATH,
) -> tuple[pd.DataFrame, DataQualityReport]:
    """
    Executa `prepare_dataset(..., include_estimated_timestamp=False)` para filtrar
    sentinelas (`speed = 255 km/h`), valores fora de faixa e rajadas 4G, aplicando em
    seguida `predict_anomalies()` com o modelo carregado (ou fallback físico caso ausente).
    """
    prepared_df, report = prepare_dataset(raw_df, include_estimated_timestamp=False)
    if prepared_df.empty:
        prepared_df["anomaly_score"] = pd.Series(dtype="float64")
        prepared_df["anomaly_label"] = pd.Series(dtype="int64")
        prepared_df["is_anomaly"] = pd.Series(dtype="bool")
        return prepared_df, report

    loaded_artifact = artifact if artifact is not None else get_loaded_model_artifact(model_path)
    if loaded_artifact is not None:
        scored_df = predict_anomalies(prepared_df, loaded_artifact, ignore_engine_off=True)
    else:
        scored_df = prepared_df.copy()
        overheating_mask = scored_df["temperature"] > OVERHEATING_MIN_CELSIUS
        idle_overrev_mask = (scored_df["speed"].fillna(0.0) <= IDLE_MAX_SPEED_KMH) & (
            scored_df["rpm"] >= 3000.0
        )
        anomaly_mask = overheating_mask | idle_overrev_mask
        scored_df["anomaly_score"] = np.where(anomaly_mask, -0.25, 0.15).astype("float64")
        scored_df["anomaly_label"] = np.where(anomaly_mask, -1, 1).astype("int64")
        scored_df["is_anomaly"] = anomaly_mask.astype(bool)

    return scored_df, report


def _is_engine_stall_row(row: pd.Series) -> bool:
    """
    Verifica condição física de motor apagado com o veículo em movimento:
    `rpm < 300` com `2 < speed <= 220` km/h.
    """
    rpm = float(row.get("rpm", 0.0) or 0.0)
    speed_val = row.get("speed")
    if speed_val is None or pd.isna(speed_val):
        return False
    speed = float(speed_val)
    return rpm < ENGINE_OFF_MAX_RPM and IDLE_MAX_SPEED_KMH < speed <= SPEED_RANGE[1]


def _is_overheating_row(row: pd.Series) -> bool:
    """
    Verifica condição física de superaquecimento crítico: `temperature > 108 °C`.
    """
    temp = float(row.get("temperature", 0.0) or 0.0)
    return temp > OVERHEATING_MIN_CELSIUS


def _to_naive_utc_datetime(ts_value: Any) -> datetime:
    """Converte um `pd.Timestamp` ou `datetime` para `datetime` UTC ingênuo."""
    if isinstance(ts_value, pd.Timestamp):
        dt = ts_value.to_pydatetime()
    elif isinstance(ts_value, datetime):
        dt = ts_value
    else:
        dt = pd.Timestamp(ts_value).to_pydatetime()
    return normalize_to_naive_utc(dt)


def _build_candidate_from_streak(
    category: str,
    streak_rows: list[pd.Series],
) -> AlertCandidate:
    """
    Constrói um `AlertCandidate` a partir de uma sequência de `>= 3` amostras consecutivas.
    """
    last_row = streak_rows[-1]
    count = len(streak_rows)
    raw_id = last_row.get("id")
    telemetry_id = int(raw_id) if raw_id is not None and pd.notna(raw_id) else None
    timestamp = _to_naive_utc_datetime(last_row["timestamp"])
    rpm = float(last_row["rpm"])
    temperature = float(last_row["temperature"])
    speed_val = last_row.get("speed")
    speed = float(speed_val) if speed_val is not None and pd.notna(speed_val) else None
    score_val = last_row.get("anomaly_score")
    score = float(score_val) if score_val is not None and pd.notna(score_val) else None

    if category == CATEGORY_ENGINE_STALL:
        speed_txt = f"{speed:.1f} km/h" if speed is not None else "-- km/h"
        return AlertCandidate(
            telemetry_id=telemetry_id,
            timestamp=timestamp,
            severity=SEVERITY_CRITICAL,
            category=CATEGORY_ENGINE_STALL,
            anomaly_type=CAUSE_ENGINE_STALL,
            message=(
                f"Motor apagado em movimento detectado por {count} leituras consecutivas "
                f"(RPM={rpm:.0f}, Velocidade={speed_txt})."
            ),
            consecutive_count=count,
            anomaly_score=score,
            rpm=rpm,
            temperature=temperature,
            speed=speed,
        )

    if category == CATEGORY_OVERHEATING:
        max_temp = max(float(r["temperature"]) for r in streak_rows)
        return AlertCandidate(
            telemetry_id=telemetry_id,
            timestamp=timestamp,
            severity=SEVERITY_CRITICAL,
            category=CATEGORY_OVERHEATING,
            anomaly_type=CAUSE_OVERHEATING,
            message=(
                f"Temperatura crítica acima de {OVERHEATING_MIN_CELSIUS:.0f} °C por {count} leituras "
                f"consecutivas (atual={temperature:.1f} °C, pico={max_temp:.1f} °C)."
            ),
            consecutive_count=count,
            anomaly_score=score,
            rpm=rpm,
            temperature=temperature,
            speed=speed,
        )

    # Anomalia do Isolation Forest
    causes = [classify_isolation_forest_cause(r) for r in streak_rows]
    # Prioriza causas específicas sobre "Anomalia multivariada" se presentes na sequência
    specific_causes = [c for c in causes if c != CAUSE_MULTIVARIATE]
    chosen_cause = specific_causes[-1] if specific_causes else causes[-1]

    scores = [
        float(r["anomaly_score"])
        for r in streak_rows
        if r.get("anomaly_score") is not None and pd.notna(r.get("anomaly_score"))
    ]
    min_score = min(scores) if scores else (score if score is not None else -0.05)
    severity = (
        SEVERITY_HIGH if min_score <= HIGH_SEVERITY_SCORE_THRESHOLD else SEVERITY_MEDIUM
    )
    speed_txt = f"{speed:.1f} km/h" if speed is not None else "N/A"
    return AlertCandidate(
        telemetry_id=telemetry_id,
        timestamp=timestamp,
        severity=severity,
        category=CATEGORY_ISOLATION_FOREST,
        anomaly_type=chosen_cause,
        message=(
            f"{chosen_cause} persistente por {count} leituras consecutivas "
            f"(score mín.={min_score:.3f}, RPM={rpm:.0f}, Temp={temperature:.1f} °C, Vel={speed_txt})."
        ),
        consecutive_count=count,
        anomaly_score=min_score,
        rpm=rpm,
        temperature=temperature,
        speed=speed,
    )


def detect_debounced_alerts(
    scored_df: pd.DataFrame,
    min_consecutive: int = MIN_CONSECUTIVE_SAMPLES,
    alert_score_threshold: float = ALERT_SCORE_THRESHOLD,
) -> list[AlertCandidate]:
    """
    Varre o DataFrame pontuado em ordem cronológica e emite um `AlertCandidate` para cada
    episódio contínuo com `>= min_consecutive` amostras consecutivas de:
    1. `engine_stall`: `rpm < 300` e `2 < speed <= 220` (`CRÍTICA`);
    2. `overheating`: `temperature > 108 °C` (`CRÍTICA`);
    3. `isolation_forest`: `is_anomaly == True` com `anomaly_score <= alert_score_threshold`
       (evitando falsos alertas na cauda rasa da condução normal), com severidade `ALTA`/`MÉDIA`.
    """
    if scored_df.empty:
        return []

    candidates: list[AlertCandidate] = []
    streaks: dict[str, list[pd.Series]] = {
        CATEGORY_ENGINE_STALL: [],
        CATEGORY_OVERHEATING: [],
        CATEGORY_ISOLATION_FOREST: [],
    }

    for _, row in scored_df.iterrows():
        is_stall = _is_engine_stall_row(row)
        is_overheat = _is_overheating_row(row)
        score_val = row.get("anomaly_score")
        score_ok = (
            score_val is not None
            and pd.notna(score_val)
            and float(score_val) <= alert_score_threshold
        )
        is_iforest = (
            bool(row.get("is_anomaly", False))
            and score_ok
            and not is_stall
            and not is_overheat
        )

        active_flags = {
            CATEGORY_ENGINE_STALL: is_stall,
            CATEGORY_OVERHEATING: is_overheat,
            CATEGORY_ISOLATION_FOREST: is_iforest,
        }

        for category, is_active in active_flags.items():
            if is_active:
                streaks[category].append(row)
            else:
                if len(streaks[category]) >= min_consecutive:
                    candidates.append(_build_candidate_from_streak(category, streaks[category]))
                streaks[category] = []

    for category in (CATEGORY_ENGINE_STALL, CATEGORY_OVERHEATING, CATEGORY_ISOLATION_FOREST):
        if len(streaks[category]) >= min_consecutive:
            candidates.append(_build_candidate_from_streak(category, streaks[category]))

    candidates.sort(key=lambda item: item.timestamp, reverse=True)
    return candidates


def telemetry_rows_to_dataframe(rows: list[Telemetry]) -> pd.DataFrame:
    """
    Converte uma lista de objetos ORM `Telemetry` em DataFrame bruto compatível
    com `prepare_dataset()`.
    """
    if not rows:
        return pd.DataFrame(columns=["id", "rpm", "temperature", "speed", "timestamp"])

    records = [
        {
            "id": row.id,
            "rpm": row.rpm,
            "temperature": row.temperature,
            "speed": row.speed,
            "timestamp": row.timestamp,
        }
        for row in rows
    ]
    return pd.DataFrame(records)


def evaluate_and_persist_online_alerts(
    db: Session,
    window_size: int = ONLINE_EVALUATION_WINDOW,
    min_consecutive: int = MIN_CONSECUTIVE_SAMPLES,
    model_path: Path | str = ANOMALY_MODEL_PATH,
) -> list[Alert]:
    """
    Avalia as últimas `window_size` amostras gravadas no SQLite para preservar
    `acceleration_ms2`, `rpm_delta` e a contagem de debounce (`>= 3`).
    Persiste ou atualiza na tabela `alerts` apenas os episódios que incluem a
    amostra limpa mais recente da janela, evitando duplicar alertas a cada segundo.
    """
    recent_rows = (
        db.query(Telemetry)
        .order_by(Telemetry.timestamp.desc(), Telemetry.id.desc())
        .limit(window_size)
        .all()
    )
    if len(recent_rows) < min_consecutive:
        return []

    raw_df = telemetry_rows_to_dataframe(list(reversed(recent_rows)))
    scored_df, _ = score_prepared_telemetry(raw_df, model_path=model_path)
    if len(scored_df) < min_consecutive:
        return []

    latest_clean_id_val = scored_df.iloc[-1].get("id")
    latest_clean_id = (
        int(latest_clean_id_val)
        if latest_clean_id_val is not None and pd.notna(latest_clean_id_val)
        else None
    )
    prev_clean_id_val = scored_df.iloc[-2].get("id") if len(scored_df) >= 2 else None
    prev_clean_id = (
        int(prev_clean_id_val)
        if prev_clean_id_val is not None and pd.notna(prev_clean_id_val)
        else None
    )
    same_episode_ids = {i for i in (prev_clean_id, latest_clean_id) if i is not None}

    candidates = detect_debounced_alerts(scored_df, min_consecutive=min_consecutive)
    persisted: list[Alert] = []

    for candidate in candidates:
        if latest_clean_id is not None and candidate.telemetry_id != latest_clean_id:
            continue

        # Verifica se já existe um alerta recente da mesma categoria na janela atual
        existing_alert = (
            db.query(Alert)
            .filter(Alert.category == candidate.category)
            .order_by(Alert.timestamp.desc(), Alert.id.desc())
            .first()
        )

        window_ids = {
            int(v)
            for v in scored_df["id"].dropna().tolist()
        }
        is_same_active_episode = (
            existing_alert is not None
            and existing_alert.status == STATUS_ACTIVE
            and existing_alert.telemetry_id in window_ids
            and candidate.consecutive_count >= existing_alert.consecutive_count
        )
        is_same_reviewed_episode = (
            existing_alert is not None
            and existing_alert.status in (STATUS_ACKNOWLEDGED, STATUS_FALSE_POSITIVE)
            and existing_alert.telemetry_id in same_episode_ids
            and candidate.consecutive_count >= existing_alert.consecutive_count
        )
        if is_same_active_episode or is_same_reviewed_episode:
            existing_alert.telemetry_id = candidate.telemetry_id
            existing_alert.timestamp = candidate.timestamp
            existing_alert.severity = candidate.severity
            existing_alert.anomaly_type = candidate.anomaly_type
            existing_alert.message = candidate.message
            existing_alert.consecutive_count = candidate.consecutive_count
            existing_alert.anomaly_score = candidate.anomaly_score
            existing_alert.rpm = candidate.rpm
            existing_alert.temperature = candidate.temperature
            existing_alert.speed = candidate.speed
            db.commit()
            db.refresh(existing_alert)
            persisted.append(existing_alert)
        else:
            new_alert = Alert(
                telemetry_id=candidate.telemetry_id,
                timestamp=candidate.timestamp,
                severity=candidate.severity,
                category=candidate.category,
                anomaly_type=candidate.anomaly_type,
                message=candidate.message,
                consecutive_count=candidate.consecutive_count,
                anomaly_score=candidate.anomaly_score,
                rpm=candidate.rpm,
                temperature=candidate.temperature,
                speed=candidate.speed,
                status=STATUS_ACTIVE,
            )
            db.add(new_alert)
            db.commit()
            db.refresh(new_alert)
            persisted.append(new_alert)

    return persisted


def sync_historical_alerts_to_db(
    db: Session,
    candidates: list[AlertCandidate],
) -> list[Alert]:
    """
    Garante que os alertas detectados por debounce em um recorte histórico (ex.: `vehicle_data.db`
    da coleta em campo) estejam persistidos na tabela `alerts` para consulta e reconhecimento
    via `PATCH /api/v1/alerts/{id}/acknowledge`.
    """
    if not candidates:
        return []

    synced: list[Alert] = []
    for candidate in reversed(candidates):
        existing = None
        if candidate.telemetry_id is not None:
            existing = (
                db.query(Alert)
                .filter(
                    Alert.telemetry_id == candidate.telemetry_id,
                    Alert.category == candidate.category,
                )
                .first()
            )
        if existing is None:
            existing = (
                db.query(Alert)
                .filter(
                    Alert.timestamp == candidate.timestamp,
                    Alert.category == candidate.category,
                )
                .first()
            )

        if existing is not None:
            synced.append(existing)
            continue

        new_alert = Alert(
            telemetry_id=candidate.telemetry_id,
            timestamp=candidate.timestamp,
            severity=candidate.severity,
            category=candidate.category,
            anomaly_type=candidate.anomaly_type,
            message=candidate.message,
            consecutive_count=candidate.consecutive_count,
            anomaly_score=candidate.anomaly_score,
            rpm=candidate.rpm,
            temperature=candidate.temperature,
            speed=candidate.speed,
            status=STATUS_ACTIVE,
        )
        db.add(new_alert)
        db.commit()
        db.refresh(new_alert)
        synced.append(new_alert)

    synced.sort(key=lambda a: (a.timestamp, a.id or 0), reverse=True)
    return synced


def build_diagnostics_payload(
    raw_df: pd.DataFrame,
    db: Session | None = None,
    model_path: Path | str = ANOMALY_MODEL_PATH,
    min_consecutive: int = MIN_CONSECUTIVE_SAMPLES,
) -> dict[str, Any]:
    """
    Executa o pipeline completo de diagnóstico para um recorte de telemetria:
    - Limpeza CRISP-DM (`prepare_dataset(..., include_estimated_timestamp=False)`);
    - Inferência com `IsolationForest` (`predict_anomalies`);
    - Detecção de alertas com debounce (`>= 3` amostras consecutivas e `score <= -0.06`);
    - Formatação dos pontos pontuados e alertas para `/api/v1/diagnostics`.
    """
    status_info = get_model_status(model_path=model_path)
    scored_df, report = score_prepared_telemetry(raw_df, model_path=model_path)
    candidates = detect_debounced_alerts(scored_df, min_consecutive=min_consecutive)

    if db is not None and candidates:
        persisted_alerts = sync_historical_alerts_to_db(db, candidates)
        alerts_out: list[Any] = persisted_alerts
    else:
        alerts_out = [
            candidate.to_dict(alert_id=index + 1)
            for index, candidate in enumerate(candidates)
        ]

    active_engine_count = (
        int((scored_df["regime"] != REGIME_ENGINE_OFF).sum())
        if not scored_df.empty and "regime" in scored_df.columns
        else int(len(scored_df))
    )
    anomaly_count = int(scored_df["is_anomaly"].sum()) if not scored_df.empty else 0
    anomaly_rate_pct = (
        round(100.0 * anomaly_count / active_engine_count, 2)
        if active_engine_count > 0
        else 0.0
    )

    points: list[dict[str, Any]] = []
    for _, row in scored_df.iterrows():
        raw_id = row.get("id")
        point_id = int(raw_id) if raw_id is not None and pd.notna(raw_id) else None
        speed_val = row.get("speed")
        rpm_per_speed_val = row.get("rpm_per_speed")
        accel_val = row.get("acceleration_ms2")
        rpm_delta_val = row.get("rpm_delta")

        points.append(
            {
                "id": point_id,
                "timestamp": _to_naive_utc_datetime(row["timestamp"]),
                "rpm": float(row["rpm"]),
                "temperature": float(row["temperature"]),
                "speed": float(speed_val) if speed_val is not None and pd.notna(speed_val) else None,
                "regime": str(row.get("regime", "unknown")),
                "rpm_per_speed": (
                    float(rpm_per_speed_val)
                    if rpm_per_speed_val is not None and pd.notna(rpm_per_speed_val)
                    else None
                ),
                "acceleration_ms2": (
                    float(accel_val) if accel_val is not None and pd.notna(accel_val) else None
                ),
                "rpm_delta": (
                    float(rpm_delta_val)
                    if rpm_delta_val is not None and pd.notna(rpm_delta_val)
                    else None
                ),
                "anomaly_score": float(row["anomaly_score"]),
                "is_anomaly": bool(row["is_anomaly"]),
            }
        )

    active_alerts_count = sum(
        1
        for a in alerts_out
        if (a.status if hasattr(a, "status") else a.get("status", STATUS_ACTIVE)) == STATUS_ACTIVE
    )

    return {
        "model_loaded": bool(status_info["model_loaded"]),
        "model_path": str(status_info["model_path"]),
        "n_estimators": int(status_info["n_estimators"]),
        "contamination": float(status_info["contamination"]),
        "alert_score_threshold": ALERT_SCORE_THRESHOLD,
        "raw_count": int(report.raw_count),
        "clean_count": int(report.clean_count),
        "active_engine_count": active_engine_count,
        "anomaly_count": anomaly_count,
        "anomaly_rate_pct": anomaly_rate_pct,
        "active_alerts_count": active_alerts_count,
        "points": points,
        "alerts": alerts_out,
    }


def acknowledge_alert_by_id(db: Session, alert_id: int) -> Alert | None:
    """
    Marca um alerta existente como reconhecido (`status = "ACKNOWLEDGED"`).
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if alert is None:
        return None
    alert.status = STATUS_ACKNOWLEDGED
    alert.acknowledged_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(alert)
    return alert


def dismiss_alert_by_id(db: Session, alert_id: int) -> Alert | None:
    """
    Marca um alerta existente como falso positivo (`status = "FALSE_POSITIVE"`),
    preservando o registro rotulado no SQLite para análise de falsos alarmes e
    retreinamento futuro do modelo preditivo.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if alert is None:
        return None
    alert.status = STATUS_FALSE_POSITIVE
    alert.acknowledged_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(alert)
    return alert
