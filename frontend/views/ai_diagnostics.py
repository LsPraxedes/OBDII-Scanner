from datetime import date
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from backend.ml.alert_engine import ALERT_SCORE_THRESHOLD, build_diagnostics_payload
from frontend.telemetry_utils import (
    BRT_TZ,
    acknowledge_alert,
    dismiss_alert,
    downsample_for_chart,
    fetch_diagnostics,
    local_day_to_utc_range,
)
from frontend.views.common import select_and_load_day_dataframe


def _prepare_points_dataframe(points: list[dict[str, Any]]) -> pd.DataFrame:
    """
    Converte a lista de pontos pontuados pelo Isolation Forest em DataFrame
    com `local_timestamp` (BRT / UTC-3) e `local_time_label` para plotagem no Altair.
    """
    if not points:
        return pd.DataFrame()

    df = pd.DataFrame(points)
    df["timestamp"] = pd.to_datetime(
        df["timestamp"], utc=True, errors="coerce", format="ISO8601"
    )
    df = df.dropna(subset=["timestamp"]).sort_values(by="timestamp", ascending=True)
    if df.empty:
        return df

    df["local_timestamp"] = df["timestamp"].dt.tz_convert(BRT_TZ).dt.tz_localize(None)
    df["local_time_label"] = df["local_timestamp"].dt.strftime("%H:%M:%S")
    df["is_anomaly"] = df["is_anomaly"].astype(bool)
    df["anomaly_score"] = pd.to_numeric(df["anomaly_score"], errors="coerce").fillna(0.0)
    return df.reset_index(drop=True)


SEVERITY_SORT_RANK = {
    "MÉDIA": 1,
    "ALTA": 2,
    "CRÍTICA": 3,
}

ALERTS_TABLE_COLUMNS = [
    "ID",
    "Timestamp (BRT)",
    "Severidade",
    "Tipo de Anomalia",
    "Leituras Consecutivas",
    "Score Isolation Forest",
    "RPM",
    "Temperatura (°C)",
    "Velocidade (km/h)",
    "Status",
]


def _format_alerts_table(alerts: list[dict[str, Any]]) -> pd.DataFrame:
    """
    Formata a lista de alertas preditivos para exibição tabular em horário local (BRT),
    mantendo colunas numéricas com tipos nativos para ordenação correta.
    """
    if not alerts:
        return pd.DataFrame(columns=ALERTS_TABLE_COLUMNS)

    rows: list[dict[str, Any]] = []
    for item in alerts:
        ts_raw = item.get("timestamp")
        ts_parsed = pd.to_datetime(ts_raw, utc=True, errors="coerce", format="ISO8601")
        if pd.notna(ts_parsed):
            ts_brt = ts_parsed.tz_convert(BRT_TZ).strftime("%Y-%m-%d %H:%M:%S")
        else:
            ts_brt = str(ts_raw or "--")

        score_val = item.get("anomaly_score")
        score_num = (
            round(float(score_val), 3)
            if score_val is not None and pd.notna(score_val)
            else None
        )
        speed_val = item.get("speed")
        speed_num = (
            round(float(speed_val), 1)
            if speed_val is not None and pd.notna(speed_val)
            else None
        )

        rows.append(
            {
                "ID": int(item.get("id", 0) or 0),
                "Timestamp (BRT)": ts_brt,
                "Severidade": str(item.get("severity", "MÉDIA")),
                "Tipo de Anomalia": str(item.get("anomaly_type", "Anomalia multivariada")),
                "Leituras Consecutivas": int(item.get("consecutive_count", 3) or 3),
                "Score Isolation Forest": score_num,
                "RPM": round(float(item.get("rpm", 0.0) or 0.0), 0),
                "Temperatura (°C)": round(float(item.get("temperature", 0.0) or 0.0), 1),
                "Velocidade (km/h)": speed_num,
                "Status": str(item.get("status", "ACTIVE")),
            }
        )
    return pd.DataFrame(rows, columns=ALERTS_TABLE_COLUMNS)


def sort_alerts_dataframe(
    alerts_df: pd.DataFrame,
    sort_by: str = "ID",
    ascending: bool = True,
) -> pd.DataFrame:
    """
    Ordena o DataFrame de alertas por qualquer uma das colunas exibidas,
    aplicando ordenação semântica para `Severidade` (`MÉDIA < ALTA < CRÍTICA`)
    e desempate determinístico por `ID`.
    """
    if alerts_df.empty or sort_by not in alerts_df.columns:
        return alerts_df.reset_index(drop=True)

    sorted_df = alerts_df.copy()
    if sort_by == "Severidade":
        sorted_df["_severity_rank"] = sorted_df["Severidade"].map(
            lambda level: SEVERITY_SORT_RANK.get(str(level), 0)
        )
        sorted_df = sorted_df.sort_values(
            by=["_severity_rank", "ID"],
            ascending=[ascending, True],
            na_position="last",
            kind="mergesort",
        ).drop(columns=["_severity_rank"])
        return sorted_df.reset_index(drop=True)

    sort_cols = ["ID"] if sort_by == "ID" else [sort_by, "ID"]
    sort_dirs = [ascending] if sort_by == "ID" else [ascending, True]
    return sorted_df.sort_values(
        by=sort_cols,
        ascending=sort_dirs,
        na_position="last",
        kind="mergesort",
    ).reset_index(drop=True)


def _load_diagnostics_for_day(
    selected_date: date | None,
    day_df: pd.DataFrame,
) -> dict[str, Any]:
    """
    Obtém o diagnóstico via endpoint `/api/v1/diagnostics` para a data selecionada.
    Caso o backend HTTP esteja indisponível ou mockado apenas em `/api/v1/telemetry`,
    executa `build_diagnostics_payload` localmente sobre `day_df`.
    """
    if selected_date is not None:
        start_utc, end_utc = local_day_to_utc_range(selected_date)
        api_payload = fetch_diagnostics(
            limit=50000,
            start_time=start_utc,
            end_time=end_utc,
            timeout_seconds=10.0,
        )
        if api_payload is not None and api_payload.get("points"):
            return api_payload

    return build_diagnostics_payload(day_df, db=None)


def render_ai_diagnostics_page() -> None:
    """
    Renderiza a página definitiva de Diagnóstico Preditivo e Detecção de Anomalias (IA)
    da Semana 8 (Fase 4): status do artefato `.pkl`, amostras avaliadas, série temporal
    em horário BRT exato com pontos atípicos destacados, curva de `anomaly_score` com
    limiares e feed de alertas com persistência temporal (debounce >= 3 leituras).
    """
    st.subheader("Detecção de Anomalias (IA)")

    selected_date, day_df = select_and_load_day_dataframe(
        selectbox_label="Sessão de referência para diagnóstico preditivo",
        empty_days_message=(
            "Conecte o backend ou carregue dados de telemetria para executar o diagnóstico preditivo."
        ),
    )

    diagnostics = _load_diagnostics_for_day(selected_date, day_df)
    model_loaded = bool(diagnostics.get("model_loaded", False))
    n_estimators = int(diagnostics.get("n_estimators", 200))
    contamination_pct = float(diagnostics.get("contamination", 0.02)) * 100.0
    alert_threshold = float(diagnostics.get("alert_score_threshold", ALERT_SCORE_THRESHOLD))
    clean_count = int(diagnostics.get("clean_count", 0))
    active_engine_count = int(diagnostics.get("active_engine_count", 0))
    anomaly_count = int(diagnostics.get("anomaly_count", 0))
    anomaly_rate_pct = float(diagnostics.get("anomaly_rate_pct", 0.0))
    alerts_list: list[dict[str, Any]] = list(diagnostics.get("alerts", []))
    active_alerts_count = int(diagnostics.get("active_alerts_count", 0))

    if model_loaded:
        st.success(
            f"🟢 **Motor Preditivo Ativo:** Artefato `isolation_forest_model.pkl` carregado "
            f"(`{n_estimators}` árvores · contaminação `{contamination_pct:.1f}%` · "
            f"alerta em `score ≤ {alert_threshold:.2f}` por `≥ 3` leituras)."
        )
    else:
        st.warning(
            "⚠️ Artefato `isolation_forest_model.pkl` não encontrado — operando em modo de "
            "contingência com regras físicas determinísticas."
        )

    cols = st.columns(4)
    cols[0].metric(
        "Modelo Preditivo",
        value="Isolation Forest (.pkl)" if model_loaded else "Contingência Física",
        delta=f"{n_estimators} árvores (seed=42)" if model_loaded else "Sem .pkl",
    )
    cols[1].metric(
        "Amostras Avaliadas",
        value=str(active_engine_count),
        delta=f"{clean_count} limpas no recorte",
    )
    cols[2].metric(
        "Pontos Atípicos (IA)",
        value=str(anomaly_count),
        delta=f"{anomaly_rate_pct:.2f} % das amostras ativas",
    )
    false_positive_count = sum(
        1 for a in alerts_list if str(a.get("status", "")) == "FALSE_POSITIVE"
    )
    alerts_delta = (
        f"{active_alerts_count} ativo(s) · {false_positive_count} falso(s)"
        if false_positive_count > 0
        else f"{active_alerts_count} ativo(s)"
    )
    cols[3].metric(
        "Alertas Detectados (Debounce ≥ 3)",
        value=str(len(alerts_list)),
        delta=alerts_delta,
    )

    points_df = _prepare_points_dataframe(diagnostics.get("points", []))
    if not points_df.empty:
        st.subheader("Linha do Tempo de Anomalias e Score do Isolation Forest")
        metric_options = {
            "Rotação do Motor (RPM)": ("rpm", "RPM", "#4C78A8"),
            "Temperatura do Arrefecimento (°C)": ("temperature", "Temperatura (°C)", "#F58518"),
            "Velocidade (km/h)": ("speed", "Velocidade (km/h)", "#54A24B"),
        }
        chosen_label = st.selectbox(
            "Variável base para sobreposição de anomalias",
            list(metric_options.keys()),
        )
        y_col, y_title, base_color = metric_options[chosen_label]

        valid_series_df = points_df.dropna(subset=["local_timestamp", y_col])
        plot_df = downsample_for_chart(valid_series_df)
        anomalies_df = valid_series_df.loc[valid_series_df["is_anomaly"]].copy()

        base_line = (
            alt.Chart(plot_df)
            .mark_line(color=base_color, strokeWidth=1.8)
            .encode(
                x=alt.X(
                    "local_timestamp:T",
                    title="Horário (BRT)",
                    scale=alt.Scale(type="utc"),
                ),
                y=alt.Y(f"{y_col}:Q", title=y_title),
                tooltip=[
                    alt.Tooltip("local_time_label:N", title="Horário (BRT)"),
                    alt.Tooltip(f"{y_col}:Q", title=y_title, format=".2f"),
                    alt.Tooltip("anomaly_score:Q", title="Anomaly Score", format=".3f"),
                    alt.Tooltip("regime:N", title="Regime"),
                ],
            )
        )

        if not anomalies_df.empty:
            anomaly_points = (
                alt.Chart(anomalies_df)
                .mark_circle(color="#E45756", size=70, opacity=0.95)
                .encode(
                    x=alt.X("local_timestamp:T", scale=alt.Scale(type="utc")),
                    y=alt.Y(f"{y_col}:Q"),
                    tooltip=[
                        alt.Tooltip("local_time_label:N", title="Horário (BRT)"),
                        alt.Tooltip(f"{y_col}:Q", title=y_title, format=".2f"),
                        alt.Tooltip("anomaly_score:Q", title="Score IA (Atípico < 0)", format=".3f"),
                        alt.Tooltip("rpm:Q", title="RPM", format=".0f"),
                        alt.Tooltip("temperature:Q", title="Temperatura (°C)", format=".1f"),
                    ],
                )
            )
            overlay_chart = (base_line + anomaly_points).interactive().properties(height=250)
        else:
            overlay_chart = base_line.interactive().properties(height=250)

        st.altair_chart(overlay_chart, use_container_width=True)

        score_plot_df = downsample_for_chart(
            points_df[["local_timestamp", "local_time_label", "anomaly_score", "is_anomaly"]].dropna()
        )
        score_line = (
            alt.Chart(score_plot_df)
            .mark_line(color="#72B7B2", strokeWidth=1.6)
            .encode(
                x=alt.X(
                    "local_timestamp:T",
                    title="Horário (BRT)",
                    scale=alt.Scale(type="utc"),
                ),
                y=alt.Y("anomaly_score:Q", title="Score Isolation Forest"),
                tooltip=[
                    alt.Tooltip("local_time_label:N", title="Horário (BRT)"),
                    alt.Tooltip("anomaly_score:Q", title="Score", format=".4f"),
                ],
            )
        )
        zero_rule = (
            alt.Chart(pd.DataFrame({"threshold": [0.0]}))
            .mark_rule(color="#F58518", strokeDash=[4, 4], strokeWidth=1.3)
            .encode(y="threshold:Q")
        )
        alert_rule = (
            alt.Chart(pd.DataFrame({"threshold": [alert_threshold]}))
            .mark_rule(color="#E45756", strokeDash=[6, 4], strokeWidth=1.6)
            .encode(y="threshold:Q")
        )
        score_chart = (score_line + zero_rule + alert_rule).interactive().properties(height=180)
        st.altair_chart(score_chart, use_container_width=True)
        st.caption(
            f"Linha tracejada laranja (`0.00`): fronteira estatística de pontos atípicos da cauda "
            f"de {contamination_pct:.0f}% do modelo. Linha tracejada vermelha (`{alert_threshold:.2f}`): "
            f"limiar de disparo de alerta operacional (exige persistência ≥ 3 leituras consecutivas, "
            f"evitando falsos positivos em arrancadas normais)."
        )

    st.subheader("Feed de Alertas Preditivos (Debounce ≥ 3 Leituras)")
    alerts_df = _format_alerts_table(alerts_list)
    if not alerts_df.empty:
        col_sort, col_dir = st.columns([2, 1])
        sort_column = col_sort.selectbox(
            "Ordenar alertas por",
            ALERTS_TABLE_COLUMNS,
            index=0,
        )
        sort_direction = col_dir.selectbox(
            "Ordem",
            ["Crescente (↑)", "Decrescente (↓)"],
            index=0,
        )
        alerts_df = sort_alerts_dataframe(
            alerts_df,
            sort_by=sort_column,
            ascending=(sort_direction == "Crescente (↑)"),
        )

    st.dataframe(
        alerts_df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "ID": st.column_config.NumberColumn("ID", format="%d"),
            "Leituras Consecutivas": st.column_config.NumberColumn(
                "Leituras Consecutivas", format="%d"
            ),
            "Score Isolation Forest": st.column_config.NumberColumn(
                "Score Isolation Forest", format="%.3f"
            ),
            "RPM": st.column_config.NumberColumn("RPM", format="%.0f"),
            "Temperatura (°C)": st.column_config.NumberColumn("Temperatura (°C)", format="%.1f"),
            "Velocidade (km/h)": st.column_config.NumberColumn("Velocidade (km/h)", format="%.1f"),
        },
    )

    alerts_by_id = {
        int(a["id"]): a
        for a in alerts_list
        if int(a.get("id", 0) or 0) > 0
    }
    ordered_alerts = [
        alerts_by_id[int(row_id)]
        for row_id in alerts_df["ID"].tolist()
        if int(row_id) in alerts_by_id
    ]
    if ordered_alerts:
        options = {
            f"Alerta #{int(a['id'])} — [{a.get('status', 'ACTIVE')}] [{a.get('severity')}] "
            f"{a.get('anomaly_type')} ({a.get('consecutive_count')} leituras)": int(a["id"])
            for a in ordered_alerts
        }
        col_sel, col_ack, col_dismiss = st.columns([3, 1, 1])
        selected_alert_label = col_sel.selectbox(
            "Selecionar alerta para classificação",
            list(options.keys()),
        )
        target_id = options[selected_alert_label]
        if col_ack.button("Reconhecer Alerta", use_container_width=True):
            updated = acknowledge_alert(target_id)
            if updated is not None:
                st.success(f"Alerta #{target_id} marcado como ACKNOWLEDGED.")
                st.rerun()
            else:
                st.warning("Não foi possível comunicar com o backend para reconhecer o alerta.")
        if col_dismiss.button("Desconhecer (Falso)", use_container_width=True):
            updated = dismiss_alert(target_id)
            if updated is not None:
                st.info(
                    f"Alerta #{target_id} marcado como FALSE_POSITIVE (registrado para retreinamento)."
                )
                st.rerun()
            else:
                st.warning("Não foi possível comunicar com o backend para desconhecer o alerta.")
    else:
        st.caption(
            "Nenhum alerta confirmado neste recorte. Leituras isoladas ou oscilações breves "
            "de condução normal não disparam alertas falsos."
        )
