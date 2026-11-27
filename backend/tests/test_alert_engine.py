"""
Testes unitários, de integração e AppTest do motor de alertas, debounce (>= 3 leituras),
persistência do timestamp de origem, endpoints REST (/api/v1/diagnostics e /api/v1/alerts)
e página Streamlit `frontend/views/ai_diagnostics.py` (Semana 8 — Fase 4).
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from streamlit.testing.v1 import AppTest

from backend.database import Alert, Base, Telemetry
from backend.main import (
    acknowledge_alert,
    create_telemetry,
    dismiss_alert,
    read_alerts,
    read_diagnostics,
)
from backend.ml.alert_engine import (
    ALERT_SCORE_THRESHOLD,
    CAUSE_ENGINE_STALL,
    CAUSE_GEAR_MISMATCH,
    CAUSE_IDLE_OVERREV,
    CAUSE_OVERHEATING,
    CATEGORY_ENGINE_STALL,
    CATEGORY_ISOLATION_FOREST,
    CATEGORY_OVERHEATING,
    SEVERITY_CRITICAL,
    build_diagnostics_payload,
    detect_debounced_alerts,
    evaluate_and_persist_online_alerts,
    get_loaded_model_artifact,
    score_prepared_telemetry,
)
from backend.mqtt_client import on_message
from backend.schemas.telemetry import TelemetryCreate
from frontend.telemetry_utils import (
    build_interactive_line_chart,
    build_overview_detail_charts,
    prepare_telemetry_dataframe,
)


@pytest.fixture()
def isolated_db(tmp_path: Path):
    """
    Cria um banco SQLite isolado em arquivo temporário para testar a persistência
    de telemetria, timestamp de origem e alertas sem tocar em `vehicle_data.db`.
    """
    db_file = tmp_path / "test_week8.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _make_sequence_df(rows_spec: list[tuple[float, float, float]]) -> pd.DataFrame:
    """
    Constrói um DataFrame cronológico (passo de 1 s) a partir de tuplas
    `(rpm, temperature, speed)`.
    """
    base_ts = datetime(2026, 11, 16, 19, 0, 0, tzinfo=timezone.utc)
    records = [
        {
            "id": idx + 1,
            "rpm": rpm,
            "temperature": temp,
            "speed": speed,
            "timestamp": (base_ts + timedelta(seconds=idx)).isoformat(),
        }
        for idx, (rpm, temp, speed) in enumerate(rows_spec)
    ]
    return pd.DataFrame(records)


def test_debounce_ignores_one_or_two_isolated_readings_and_triggers_on_three():
    """
    Garante que 1 ou 2 leituras anômalas consecutivas NÃO gerem alerta,
    enquanto 3 leituras consecutivas disparam o alerta com `consecutive_count == 3`.
    """
    # 1 e 2 leituras de superaquecimento intercaladas com leituras normais
    df_two = _make_sequence_df(
        [
            (950.0, 88.0, 0.0),
            (960.0, 115.0, 0.0),  # 1 isolada
            (950.0, 88.0, 0.0),
            (960.0, 114.0, 0.0),  # 1ª
            (965.0, 116.0, 0.0),  # 2ª consecutiva
            (950.0, 88.0, 0.0),  # volta ao normal antes da 3ª
        ]
    )
    scored_two, _ = score_prepared_telemetry(df_two)
    alerts_two = detect_debounced_alerts(scored_two)
    assert alerts_two == []

    # Agora 3 leituras consecutivas de superaquecimento (> 108 °C)
    df_three = _make_sequence_df(
        [
            (950.0, 88.0, 0.0),
            (960.0, 112.0, 0.0),
            (965.0, 115.0, 0.0),
            (970.0, 118.0, 0.0),
        ]
    )
    scored_three, _ = score_prepared_telemetry(df_three)
    alerts_three = detect_debounced_alerts(scored_three)
    overheat_alerts = [a for a in alerts_three if a.category == CATEGORY_OVERHEATING]
    assert len(overheat_alerts) == 1
    assert overheat_alerts[0].severity == SEVERITY_CRITICAL
    assert overheat_alerts[0].anomaly_type == CAUSE_OVERHEATING
    assert overheat_alerts[0].consecutive_count == 3


def test_engine_stall_in_motion_vs_speed_sentinel_255_ignored():
    """
    Valida que motor apagado em movimento (`rpm < 300` com `2 < speed <= 220` por >= 3 amostras)
    gera alerta CRÍTICO, enquanto a sentinela `speed = 255.0 km/h` (0xFF) é descartada
    pela limpeza e NÃO produz alerta falso de engine stall.
    """
    # 3 leituras com RPM=0 e speed=255.0 (sentinela CAN 0xFF quando desligado)
    df_sentinel = _make_sequence_df(
        [
            (950.0, 88.0, 0.0),
            (0.0, 87.0, 255.0),
            (0.0, 87.0, 255.0),
            (0.0, 87.0, 255.0),
        ]
    )
    scored_sentinel, report = score_prepared_telemetry(df_sentinel)
    assert report.removed_by_rule["speed_sentinel_255"] == 3
    assert detect_debounced_alerts(scored_sentinel) == []

    # 3 leituras reais de engine stall em movimento (RPM=150, speed=42 km/h)
    df_stall = _make_sequence_df(
        [
            (2100.0, 86.0, 45.0),
            (180.0, 86.0, 44.0),
            (120.0, 86.0, 42.0),
            (0.0, 86.0, 40.0),
        ]
    )
    scored_stall, _ = score_prepared_telemetry(df_stall)
    alerts_stall = detect_debounced_alerts(scored_stall)
    stall_alerts = [a for a in alerts_stall if a.category == CATEGORY_ENGINE_STALL]
    assert len(stall_alerts) == 1
    assert stall_alerts[0].severity == SEVERITY_CRITICAL
    assert stall_alerts[0].anomaly_type == CAUSE_ENGINE_STALL
    assert stall_alerts[0].consecutive_count == 3


def test_isolation_forest_debounced_causes_and_graceful_fallback(tmp_path: Path):
    """
    Verifica a rotulagem de causas do Isolation Forest (`Sobre-rotação em marcha lenta`
    e `Relação RPM/velocidade incoerente`) e o fallback gracioso quando o `.pkl` não existe.
    """
    missing_path = tmp_path / "non_existent_model.pkl"
    assert get_loaded_model_artifact(missing_path, force_reload=True) is None

    # 3 leituras consecutivas de sobre-rotação em marcha lenta (4800 RPM parado)
    df_idle_overrev = _make_sequence_df(
        [
            (950.0, 88.0, 0.0),
            (4600.0, 89.0, 0.0),
            (4850.0, 89.0, 0.0),
            (5100.0, 90.0, 0.0),
        ]
    )
    scored_overrev, _ = score_prepared_telemetry(df_idle_overrev)
    alerts_overrev = detect_debounced_alerts(scored_overrev)
    iforest_overrev = [a for a in alerts_overrev if a.category == CATEGORY_ISOLATION_FOREST]
    assert len(iforest_overrev) == 1
    assert iforest_overrev[0].anomaly_type == CAUSE_IDLE_OVERREV
    assert iforest_overrev[0].consecutive_count == 3

    # 3 leituras consecutivas de relação RPM/velocidade incoerente (5200 RPM a 10 km/h -> 520)
    df_gear = _make_sequence_df(
        [
            (2000.0, 86.0, 35.0),
            (5100.0, 88.0, 10.0),
            (5250.0, 88.0, 10.0),
            (5400.0, 89.0, 11.0),
        ]
    )
    scored_gear, _ = score_prepared_telemetry(df_gear)
    alerts_gear = detect_debounced_alerts(scored_gear)
    iforest_gear = [a for a in alerts_gear if a.category == CATEGORY_ISOLATION_FOREST]
    assert len(iforest_gear) == 1
    assert iforest_gear[0].anomaly_type == CAUSE_GEAR_MISMATCH
    assert iforest_gear[0].anomaly_score <= ALERT_SCORE_THRESHOLD


def test_normal_driving_trip_produces_zero_false_alerts_and_charts_use_utc_brt_scale():
    """
    Valida de forma determinística (desacoplada do banco vivo `vehicle_data.db`) que
    uma sequência nominal de condução gera ZERO alertas falsos com `ALERT_SCORE_THRESHOLD = -0.06`
    e debounce >= 3, e garante que os gráficos Altair usem `scale.type == "utc"` sobre
    `local_timestamp` para exibir o horário BRT exato.
    """
    normal_df = _make_sequence_df(
        [
            (950.0, 87.0, 0.0),
            (960.0, 87.0, 0.0),
            (1350.0, 87.0, 12.0),
            (1850.0, 86.0, 24.0),
            (2150.0, 86.0, 34.0),
            (2300.0, 85.0, 42.0),
            (2400.0, 85.0, 48.0),
            (2200.0, 85.0, 45.0),
            (1750.0, 86.0, 30.0),
            (1200.0, 86.0, 15.0),
            (950.0, 87.0, 0.0),
            (945.0, 87.0, 0.0),
        ]
    )
    diag = build_diagnostics_payload(normal_df, db=None)
    assert diag["alerts"] == []
    assert diag["alert_score_threshold"] == ALERT_SCORE_THRESHOLD

    chart_df = prepare_telemetry_dataframe(
        [
            {
                "id": 1,
                "rpm": 950.0,
                "temperature": 88.0,
                "speed": 0.0,
                "timestamp": "2026-11-16T18:27:13Z",
            },
            {
                "id": 2,
                "rpm": 2100.0,
                "temperature": 88.0,
                "speed": 36.0,
                "timestamp": "2026-11-16T18:27:14Z",
            },
        ]
    )
    assert list(chart_df["local_time_label"]) == ["15:27:13", "15:27:14"]

    line_spec = build_interactive_line_chart(chart_df, "rpm", "RPM", "#FF4B4B").to_dict()
    assert line_spec["encoding"]["x"]["scale"]["type"] == "utc"

    overview_spec = build_overview_detail_charts(
        chart_df, [("rpm", "RPM", "#FF4B4B")]
    ).to_dict()
    assert overview_spec["vconcat"][0]["encoding"]["x"]["scale"]["type"] == "utc"
    assert overview_spec["vconcat"][1]["encoding"]["x"]["scale"]["type"] == "utc"


def test_origin_timestamp_persistence_and_fallback_in_http_and_mqtt(isolated_db):
    """
    Valida que `timestamp` enviado no payload JSON (ESP32 via SNTP) é normalizado para UTC
    e persistido no SQLite tanto via `create_telemetry` quanto via `mqtt_client.on_message`,
    e que a omissão de `timestamp` mantém o fallback `datetime.now(timezone.utc)`.
    """
    # 1. HTTP/REST com timestamp explícito em fuso -03:00 (BRT)
    origin_ts_brt = datetime(2026, 11, 18, 15, 30, 45, tzinfo=timezone(timedelta(hours=-3)))
    created_with_ts = create_telemetry(
        TelemetryCreate(rpm=2150.0, temperature=87.0, speed=48.0, timestamp=origin_ts_brt),
        db=isolated_db,
    )
    assert created_with_ts.timestamp.replace(tzinfo=None) == datetime(2026, 11, 18, 18, 30, 45)

    # 2. HTTP/REST sem timestamp (fallback para horário atual UTC)
    before_utc = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=2)
    created_fallback = create_telemetry(
        TelemetryCreate(rpm=950.0, temperature=88.0, speed=0.0),
        db=isolated_db,
    )
    assert created_fallback.timestamp.replace(tzinfo=None) >= before_utc

    # 3. MQTT `on_message` com timestamp explícito ISO-8601 no JSON
    mock_msg = MagicMock()
    mock_msg.topic = "ls-praxedes/scanner-obd2/qsr5c99"
    mock_msg.payload = json.dumps(
        {
            "rpm": 2400.0,
            "temperature": 86.0,
            "speed": 60.0,
            "timestamp": "2026-11-18T19:15:10Z",
        }
    ).encode("utf-8")

    # Usa proxy que delega para `isolated_db` sem fechá-la ao final de `on_message`
    session_proxy = MagicMock(wraps=isolated_db)
    session_proxy.close = MagicMock()
    with patch("backend.mqtt_client.SessionLocal", return_value=session_proxy):
        on_message(MagicMock(), None, mock_msg)

    mqtt_saved = (
        isolated_db.query(Telemetry)
        .filter(Telemetry.rpm == 2400.0, Telemetry.speed == 60.0)
        .first()
    )
    assert mqtt_saved is not None
    assert mqtt_saved.timestamp.replace(tzinfo=None) == datetime(2026, 11, 18, 19, 15, 10)


def test_online_ingestion_alerts_and_diagnostics_endpoints(isolated_db):
    """
    Testa o fluxo E2E de ingestão online com debounce (>= 3), listagem em `/api/v1/alerts`,
    reconhecimento via `PATCH /api/v1/alerts/{id}/acknowledge` e diagnóstico em `/api/v1/diagnostics`.
    """
    base_ts = datetime(2026, 11, 18, 20, 0, 0, tzinfo=timezone.utc)
    # 1 leitura normal + 3 leituras consecutivas de superaquecimento (114–118 °C)
    samples = [
        (950.0, 88.0, 0.0),
        (980.0, 114.0, 0.0),
        (990.0, 116.0, 0.0),
        (1000.0, 118.0, 0.0),
    ]
    for idx, (rpm, temp, speed) in enumerate(samples):
        create_telemetry(
            TelemetryCreate(
                rpm=rpm,
                temperature=temp,
                speed=speed,
                timestamp=base_ts + timedelta(seconds=idx),
            ),
            db=isolated_db,
        )

    alerts = read_alerts(
        limit=50,
        start_time=None,
        end_time=None,
        severity=SEVERITY_CRITICAL,
        status="ACTIVE",
        db=isolated_db,
    )
    assert len(alerts) == 1
    alert_obj = alerts[0]
    assert alert_obj.category == CATEGORY_OVERHEATING
    assert alert_obj.consecutive_count == 3

    # Uma 4ª leitura consecutiva do mesmo episódio deve atualizar o alerta ativo em vez de duplicar
    create_telemetry(
        TelemetryCreate(
            rpm=1010.0,
            temperature=119.0,
            speed=0.0,
            timestamp=base_ts + timedelta(seconds=4),
        ),
        db=isolated_db,
    )
    evaluate_and_persist_online_alerts(isolated_db)
    active_alerts = isolated_db.query(Alert).filter(Alert.status == "ACTIVE").all()
    assert len(active_alerts) == 1
    assert active_alerts[0].consecutive_count == 4

    # Reconhece o alerta via handler do endpoint PATCH
    acked = acknowledge_alert(alert_id=alert_obj.id, db=isolated_db)
    assert acked.status == "ACKNOWLEDGED"
    assert acked.acknowledged_at is not None

    # Desconhece o alerta como falso positivo via handler do endpoint PATCH /dismiss
    dismissed = dismiss_alert(alert_id=alert_obj.id, db=isolated_db)
    assert dismissed.status == "FALSE_POSITIVE"
    assert dismissed.acknowledged_at is not None

    # Verifica erro 404 para ID inexistente
    with pytest.raises(HTTPException) as exc_info:
        dismiss_alert(alert_id=999999, db=isolated_db)
    assert exc_info.value.status_code == 404

    # Filtra alertas rotulados como falsos positivos para retreinamento
    false_positives = read_alerts(
        limit=50,
        start_time=None,
        end_time=None,
        severity=None,
        status="FALSE_POSITIVE",
        db=isolated_db,
    )
    assert len(false_positives) == 1
    assert false_positives[0].id == alert_obj.id

    # Uma nova leitura consecutiva do MESMO episódio já marcado como FALSE_POSITIVE
    # deve manter o status rotulado sem duplicar um novo alerta ACTIVE
    create_telemetry(
        TelemetryCreate(
            rpm=1020.0,
            temperature=120.0,
            speed=0.0,
            timestamp=base_ts + timedelta(seconds=5),
        ),
        db=isolated_db,
    )
    assert isolated_db.query(Alert).count() == 1
    assert isolated_db.query(Alert).first().status == "FALSE_POSITIVE"
    assert isolated_db.query(Alert).first().consecutive_count == 5

    # Consulta o diagnóstico consolidado e garante preservação do status FALSE_POSITIVE
    diag = read_diagnostics(limit=100, start_time=None, end_time=None, db=isolated_db)
    assert diag["clean_count"] == 6
    assert diag["anomaly_count"] >= 5
    assert diag["alert_score_threshold"] == ALERT_SCORE_THRESHOLD
    assert diag["active_alerts_count"] == 0
    assert len(diag["points"]) == 6
    assert len(diag["alerts"]) >= 1
    assert diag["alerts"][0].status == "FALSE_POSITIVE"


def _run_ai_diagnostics_for_apptest(
    sample_days: list[dict],
    sample_data: list[dict],
) -> None:
    """
    Função auxiliar para renderizar `views/ai_diagnostics.py` dentro do Streamlit AppTest.
    """
    from unittest.mock import patch

    from frontend.views.ai_diagnostics import render_ai_diagnostics_page

    with (
        patch("frontend.views.common.fetch_telemetry_days", return_value=sample_days),
        patch("frontend.views.common.fetch_telemetry", return_value=sample_data),
        patch("frontend.views.ai_diagnostics.fetch_diagnostics", return_value=None),
    ):
        render_ai_diagnostics_page()


def test_ai_diagnostics_page_renders_real_metrics_and_alerts_in_apptest():
    """
    Valida a renderização real de `frontend/views/ai_diagnostics.py` via `AppTest`
    com modelo `.pkl` carregado, Índice de Saúde, gráficos Altair e feed de alertas.
    """
    sample_days = [
        {
            "date": "2026-11-16",
            "count": 4,
            "first_timestamp": "2026-11-16T18:00:00",
            "last_timestamp": "2026-11-16T18:00:03",
        }
    ]
    raw_df = _make_sequence_df(
        [
            (950.0, 88.0, 0.0),
            (980.0, 113.0, 0.0),
            (990.0, 115.0, 0.0),
            (1000.0, 117.0, 0.0),
        ]
    )
    sample_data = raw_df.to_dict(orient="records")
    diag_payload = build_diagnostics_payload(raw_df, db=None)
    assert diag_payload["model_loaded"] is True
    assert len(diag_payload["alerts"]) >= 1

    at = AppTest.from_function(
        _run_ai_diagnostics_for_apptest,
        kwargs={
            "sample_days": sample_days,
            "sample_data": sample_data,
        },
    )
    at.run()
    assert not at.exception
    assert len(at.metric) == 4
    assert at.metric[0].value == "Isolation Forest (.pkl)"
    assert at.metric[1].label == "Amostras Avaliadas"
    assert at.metric[1].value == "4"
    assert int(at.metric[3].value) >= 1
    assert len(at.dataframe) == 1
    button_labels = [btn.label for btn in at.button]
    assert "Reconhecer Alerta" in button_labels
    assert "Desconhecer (Falso)" in button_labels


def test_alerts_table_sorting_by_all_columns():
    """
    Valida a ordenação do feed de alertas por ID, severidade semântica,
    score numérico do Isolation Forest e demais variáveis operacionais.
    """
    from frontend.views.ai_diagnostics import (
        ALERTS_TABLE_COLUMNS,
        _format_alerts_table,
        sort_alerts_dataframe,
    )

    sample_alerts = [
        {
            "id": 3,
            "timestamp": "2026-11-16T18:32:25Z",
            "severity": "ALTA",
            "anomaly_type": "Variação brusca de RPM/aceleração",
            "consecutive_count": 5,
            "anomaly_score": -0.116,
            "rpm": 1979.0,
            "temperature": 87.0,
            "speed": 20.0,
            "status": "ACTIVE",
        },
        {
            "id": 1,
            "timestamp": "2026-11-16T18:27:13Z",
            "severity": "CRÍTICA",
            "anomaly_type": "Superaquecimento (> 108 °C)",
            "consecutive_count": 4,
            "anomaly_score": -0.540,
            "rpm": 3524.0,
            "temperature": 115.0,
            "speed": 10.0,
            "status": "ACKNOWLEDGED",
        },
        {
            "id": 2,
            "timestamp": "2026-11-16T18:27:18Z",
            "severity": "MÉDIA",
            "anomaly_type": "Relação RPM/velocidade incoerente",
            "consecutive_count": 3,
            "anomaly_score": -0.072,
            "rpm": 3698.0,
            "temperature": 86.0,
            "speed": 23.0,
            "status": "ACTIVE",
        },
    ]
    df = _format_alerts_table(sample_alerts)
    assert list(df.columns) == ALERTS_TABLE_COLUMNS

    # Ordenação padrão por ID crescente
    by_id = sort_alerts_dataframe(df, sort_by="ID", ascending=True)
    assert by_id["ID"].tolist() == [1, 2, 3]

    # Severidade semântica decrescente: CRÍTICA -> ALTA -> MÉDIA
    by_sev_desc = sort_alerts_dataframe(df, sort_by="Severidade", ascending=False)
    assert by_sev_desc["Severidade"].tolist() == ["CRÍTICA", "ALTA", "MÉDIA"]

    # Score numérico crescente (mais anômalo primeiro: -0.540 < -0.116 < -0.072)
    by_score_asc = sort_alerts_dataframe(df, sort_by="Score Isolation Forest", ascending=True)
    assert by_score_asc["ID"].tolist() == [1, 3, 2]

    # Variáveis físicas e todas as demais colunas suportadas sem erro
    assert sort_alerts_dataframe(df, sort_by="RPM", ascending=False)["ID"].tolist() == [2, 1, 3]
    assert (
        sort_alerts_dataframe(df, sort_by="Temperatura (°C)", ascending=False)["ID"].tolist()
        == [1, 3, 2]
    )
    assert (
        sort_alerts_dataframe(df, sort_by="Velocidade (km/h)", ascending=True)["ID"].tolist()
        == [1, 3, 2]
    )
    for col in ALERTS_TABLE_COLUMNS:
        assert len(sort_alerts_dataframe(df, sort_by=col, ascending=True)) == 3
        assert len(sort_alerts_dataframe(df, sort_by=col, ascending=False)) == 3
