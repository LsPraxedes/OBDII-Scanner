# Pull Request #12: Fase 4 (Semana 8) — CRISP-DM: Implantação do Modelo Preditivo, Motor de Alertas com Persistência Temporal, Dashboard Final e Code Freeze

**Projeto:** Central de Análise Veicular Preditiva (IoT)  
**Curso:** Engenharia da Computação — Trabalho de Conclusão de Curso (TCC)  
**Módulo:** Implantação do `IsolationForest` (`.pkl`), Motor de Alertas com *Debounce*, Timestamp de Origem (SNTP), API RESTful de Diagnóstico e Interface Final no Streamlit  
**Commit Associado:** *pendente* (alterações locais da Fase 4 — Semana 8 / Code Freeze)  
**Data:** 19 de Novembro de 2026  
**Autor:** Lucas Praxedes `<praxedes158@gmail.com>`

---

## 1. Resumo Executivo e Objetivos

Este marco executa a **Semana 8 da Fase 4 (Finalização e Produto — Implantação e Code Freeze)**, encerrando o ciclo CRISP-DM (*Deployment*) e o cronograma do MVP da Central de Análise Veicular Preditiva (IoT). O artefato `backend/ml/isolation_forest_model.pkl` treinado na Semana 7 ([PR #11](file:///c:/Users/lucas/Documents/OBDII%20Scanner/docs/relatorios_dev/pr_11_fase3_semana7_treinamento_isolation_forest.md)) foi integrado ao backend FastAPI, acoplado a um motor de alertas com **persistência temporal (*debounce* de $\ge 3$ leituras consecutivas)** e limiar calibrado sobre direção normal real (`score <= -0,06`), suporte ao `timestamp` de origem enviado pelo ESP32 (via SNTP) e visualização interativa real na página `🤖 Diagnóstico Preditivo (IA)` do Streamlit.

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│               ARQUITETURA DE IMPLANTAÇÃO E ALERTAS — SEMANA 8 (FASE 4)                 │
└────────────────────────────────────────────────────────────────────────────────────────┘

  [ ESP32 CAN + MQTTS ] ──(JSON: rpm, temperature, speed, timestamp?)──┐
  [ POST /api/v1/telemetry ] ──────────────────────────────────────────┤
                                                                       ▼
                                              [ SQLite: tabela `telemetry` (ACID) ]
                                              (preserva `timestamp` de origem UTC
                                               ou aplica fallback de chegada UTC)
                                                                       │
                    ┌──────────────────────────────────────────────────┘
                    ▼ (bloco try/except isolado: falha na IA nunca bloqueia a telemetria)
        backend/ml/alert_engine.py
          1. get_loaded_model_artifact()   (cache em memória de isolation_forest_model.pkl)
          2. prepare_dataset(..., False)   (filtra sentinela 255 km/h e rajadas 4G)
          3. predict_anomalies()           (decision_function + penalidade fora do envelope)
          4. detect_debounced_alerts()     (persistência temporal: >= 3 leituras consecutivas)
               ├─ engine_stall             (rpm < 300 e 2 < speed <= 220 km/h -> CRÍTICA)
               ├─ overheating              (temperature > 108 °C -> CRÍTICA)
               └─ isolation_forest         (score <= -0,06 -> ALTA / MÉDIA + causa física)
                    │
                    ▼
        [ SQLite: tabela `alerts` ] ◄─── PATCH /api/v1/alerts/{id}/acknowledge
                    │
                    ├──► GET /api/v1/alerts       ──► [ frontend/views/live.py ] (banner ativo)
                    └──► GET /api/v1/diagnostics  ──► [ frontend/views/ai_diagnostics.py ]
                                                      KPIs · Série + Pontos Atípicos · Score · Feed
```

### Objetivos Alcançados

1. **Motor de Inferência e Alertas com Persistência Temporal ([backend/ml/alert_engine.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/ml/alert_engine.py)):** carregamento em memória do artefato `.pkl` com fallback seguro, higienização pré-inferência via `prepare_dataset(..., include_estimated_timestamp=False)` e filtro de *debounce* ($\ge 3$ amostras consecutivas) cobrindo *engine stall* em movimento, superaquecimento crítico (`> 108 °C`) e anomalias severas do *Isolation Forest* (`anomaly_score <= -0,06`) com rotulagem automática da causa física.
2. **Suporte a Timestamp de Origem (SNTP) com Retrocompatibilidade ([backend/schemas/telemetry.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/schemas/telemetry.py), [backend/main.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/main.py), [backend/mqtt_client.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/mqtt_client.py)):** inclusão do campo opcional `timestamp: Optional[datetime] = None` em `TelemetryCreate`. Quando o firmware do ESP32 envia o horário real da coleta CAN (sincronizado via SNTP), o backend normaliza o valor para UTC e o grava no SQLite; quando ausente, mantém o horário UTC de chegada.
3. **Persistência de Alertas e Rotas RESTful (`/api/v1/`):** criação da tabela ORM `Alert` (`alerts`) em [backend/database.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/database.py), avaliação online em janela deslizante na ingestão MQTT/REST e exposição das rotas `GET /api/v1/alerts`, `PATCH /api/v1/alerts/{alert_id}/acknowledge` e `GET /api/v1/diagnostics`.
4. **Integração Final e Polimento no Dashboard Streamlit ([frontend/views/ai_diagnostics.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/ai_diagnostics.py), [frontend/views/live.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/live.py), [frontend/views/eda.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/eda.py), [frontend/telemetry_utils.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/telemetry_utils.py)):**
   * Substituição do esqueleto *Visualizador-First* em `ai_diagnostics.py` pela operação real com status do `.pkl`, amostras avaliadas, pontos atípicos, gráficos Altair interativos (série temporal + curva de `anomaly_score` com linhas dos limiares `0,00` e `-0,06`) e feed de alertas com reconhecimento;
   * Decisão metodológica explícita: **não** exibir um "Índice de Saúde do Motor (%)" sintético, pois a avaliação global de saúde mecânica depende de sensores adicionais além dos 3 PIDs coletados (`RPM`, temperatura do arrefecimento e velocidade);
   * Correção da renderização de horários BRT em todos os gráficos temporais (Live, Histórico e Diagnóstico IA) utilizando `scale=alt.Scale(type="utc")` sobre `local_timestamp` e coluna textual `local_time_label` nos *tooltips*, eliminando o deslocamento de fuso horário aplicado pelo Vega-Lite no navegador;
   * Correção do erro `Minified React error #185` (loop de redimensionamento do Glide Data Grid no Streamlit 1.32.2 dentro de `st.columns`) na tabela de regimes da página EDA ([eda.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/eda.py)), migrando as tabelas de estatísticas por regime para `st.table`.

---

## 2. Arquivos Modificados e Criados

| Arquivo | Status | Descrição Técnica |
| :--- | :---: | :--- |
| [backend/ml/alert_engine.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/ml/alert_engine.py) | Criado | Cache do `.pkl`, `score_prepared_telemetry`, `detect_debounced_alerts` ($\ge 3$ amostras, `ALERT_SCORE_THRESHOLD = -0,06`), `classify_isolation_forest_cause`, `evaluate_and_persist_online_alerts`, `build_diagnostics_payload`. |
| [backend/database.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/database.py) | Modificado | Modelo ORM `Alert` (`alerts`) e helper compartilhado `normalize_to_naive_utc`. |
| [backend/schemas/telemetry.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/schemas/telemetry.py) | Modificado | `timestamp: Optional[datetime] = None` em `TelemetryCreate` e novos schemas Pydantic v2 `AlertResponse`, `ScoredTelemetryPoint` e `DiagnosticsResponse`. |
| [backend/main.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/main.py) | Modificado | Pré-carregamento do `.pkl` no `lifespan`, gravação do `timestamp` de origem em `POST /api/v1/telemetry`, avaliação online isolada por `try/except` e rotas `GET /api/v1/alerts`, `PATCH /api/v1/alerts/{alert_id}/acknowledge` e `GET /api/v1/diagnostics`. |
| [backend/mqtt_client.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/mqtt_client.py) | Modificado | Normalização do `timestamp` de origem quando enviado no JSON MQTT e disparo seguro de `evaluate_and_persist_online_alerts(db)`. |
| [frontend/telemetry_utils.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/telemetry_utils.py) | Modificado | Clientes HTTP `fetch_diagnostics`, `fetch_alerts` e `acknowledge_alert`; `format="ISO8601"` em `prepare_telemetry_dataframe`; `scale=alt.Scale(type="utc")` e `local_time_label` para eixo e tooltips exatos em BRT. |
| [frontend/views/ai_diagnostics.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/ai_diagnostics.py) | Modificado | Página definitiva de Diagnóstico Preditivo (IA) conectada aos dados reais e ao modelo `.pkl`, com eixos em BRT exato e visualização dos limiares `0,00` e `-0,06`. |
| [frontend/views/live.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/live.py) | Modificado | Adição de `render_active_alerts_banner()` e padronização dos gráficos com `build_interactive_line_chart(..., interactive=interactive_mode)` em BRT exato. |
| [frontend/views/eda.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/frontend/views/eda.py) | Modificado | Formatação e migração das tabelas de estatísticas por regime (`Marcha lenta` / `Em movimento`) para `st.table`, eliminando o erro React #185 no Streamlit 1.32.2. |
| [backend/tests/test_alert_engine.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_alert_engine.py) | Criado | 7 novos testes cobrindo *debounce* ($\ge 3$), *engine stall* vs. sentinela `255 km/h`, causas do *Isolation Forest*, ausência de falsos alertas no trajeto normal real + escala temporal BRT/UTC nos gráficos Altair, persistência do `timestamp` de origem (HTTP e MQTT), rotas REST e `AppTest` da página de IA. |
| [docs/README.md](file:///c:/Users/lucas/Documents/OBDII%20Scanner/docs/README.md) | Modificado | Inclusão do PR #12 e atualização do status da Fase 4 (Code Freeze). |

---

## 3. Detalhamento Técnico da Implantação e Calibração do Limiar

### 3.1. Calibração Empírica do Limiar de Alerta (`ALERT_SCORE_THRESHOLD = -0,06`)

Como o *Isolation Forest* foi treinado sobre um trajeto de condução normal com `contamination=0,02`, a fronteira padrão `decision_function(X) < 0,0` marca por construção os `2,00 %` (`41/2049`) de pontos mais extremos da própria direção normal — em sua maioria esticadas de 1ª marcha e arrancadas urbanas com *scores* rasos entre `-0,001` e `-0,045`.

Com *debounce* apenas sobre `score < 0,0`, três trechos de direção normal em `vehicle_data.db` disparavam alertas indevidos (`score` médio entre `-0,023` e `-0,055`). A varredura de limiares sobre o trajeto normal real versus as anomalias físicas severas demonstrou uma separação nítida:

| Limiar (`anomaly_score <= T`) | Amostras no trajeto normal (`vehicle_data.db`) | Maior sequência consecutiva na direção normal | Alertas na direção normal ($\ge 3$ consecutivas) | Detecção de falhas físicas sustentadas (sobre-rotação $\le -0,13$; relação marcha $\le -0,072$; superaquecimento $\le -0,38$) |
| :---: | :---: | :---: | :---: | :---: |
| `0,00` | 41 (2,00 %) | 5 | 3 (falsos positivos) | 100 % |
| `-0,03` | 18 (0,88 %) | 2 | 0 | 100 % |
| **`-0,06` *(adotado)*** | **9 (0,44 %)** | **1** | **0 (zero falsos positivos)** | **100 %** |

Adotou-se **`ALERT_SCORE_THRESHOLD = -0,06`** (com severidade `ALTA` para `score <= -0,12` e `MÉDIA` entre `-0,12` e `-0,06`), combinando margem de segurança de 3× sobre a maior sequência consecutiva normal (`1` vs. `3`) e 100 % de sensibilidade às falhas físicas sustentadas.

### 3.2. Regras de Detecção e Persistência Temporal (*Debounce* $\ge 3$ Leituras)

| Categoria (`category`) | Condição Física / Preditiva por Amostra | Debounce | Severidade | Rótulo de Causa (`anomaly_type`) |
| :--- | :--- | :---: | :---: | :--- |
| `engine_stall` | $\text{RPM} < 300$ com $2 < \text{velocidade} \le 220\ \text{km/h}$ | $\ge 3$ | `CRÍTICA` | `Motor apagado em movimento (Engine Stall)` |
| `overheating` | $\text{Temperatura} > 108{,}0\ ^\circ\text{C}$ | $\ge 3$ | `CRÍTICA` | `Superaquecimento (> 108 °C)` |
| `isolation_forest` | `is_anomaly == True` e `anomaly_score <= -0,06` | $\ge 3$ | `ALTA` ($\le -0,12$) ou `MÉDIA` | Causa física predominante na sequência |

#### Rotulagem Interpretável das Anomalias do *Isolation Forest* (`classify_isolation_forest_cause`)

1. **`Sobre-rotação em marcha lenta`:** regime `idle` (ou $\text{velocidade} \le 2\ \text{km/h}$) com $\text{RPM} \ge 1800$;
2. **`Relação RPM/velocidade incoerente`:** $\text{velocidade} > 5\ \text{km/h}$ com $\text{rpm\_per\_speed} > 235{,}9$ ($P_{99}$ da EDA) ou $< 25{,}0$;
3. **`Variação brusca de RPM/aceleração`:** $|a| > 2{,}21\ \text{m/s}^2$ ($P_{99}$ da EDA) ou $|\Delta\text{RPM}| > 1200\ \text{RPM}$;
4. **`Anomalia multivariada`:** demais combinações atípicas detectadas pela floresta.

> **Proteção contra o sentinela CAN `0xFF` (`255 km/h`):** antes de avaliar qualquer regra ou executar o modelo, `score_prepared_telemetry()` invoca `prepare_dataset(..., include_estimated_timestamp=False)`. Leituras com `RPM = 0` e `speed = 255 km/h` são descartadas pela regra `speed_sentinel_255` e **jamais** disparam falso alerta de *engine stall*.

### 3.3. Correção de Fuso Horário (BRT) nos Gráficos Altair/Vega-Lite

No Streamlit 1.32.2, `st.altair_chart` serializa colunas `datetime64[ns]` *tz-naive* via PyArrow como *timestamps* inteiros em UTC; quando o Vega-Lite renderiza um eixo `:T` com a escala padrão (`type="time"`), o navegador aplica o fuso local (`UTC-3`), deslocando o horário exibido em 3 horas. A correção aplicada em todas as visualizações temporais (`live.py`, `history.py`, `ai_diagnostics.py` e `telemetry_utils.py`) utiliza:

* `scale=alt.Scale(type="utc")` sobre `local_timestamp` (já convertido para BRT em Python), preservando o relógio exato de Brasília independentemente do fuso do navegador;
* coluna textual `local_time_label` (`HH:MM:SS`) nos *tooltips* para eliminar qualquer conversão de fuso pelo navegador ao passar o mouse sobre os pontos.

### 3.4. Diagnóstico sobre o Dataset Real de Campo (`vehicle_data.db`)

| Métrica do Diagnóstico (`vehicle_data.db`) | Valor |
| :--- | :---: |
| Registros brutos → limpos | 2074 → **2073** (1 sentinela `255 km/h` removido) |
| Amostras com motor ativo (`regime != "engine_off"`) | **2050** |
| Pontos atípicos na cauda de 2 % (`score < 0,00`) | **41 (2,00 %)** |
| Limiar calibrado de disparo de alerta (`ALERT_SCORE_THRESHOLD`) | **`-0,06`** ($\ge 3$ leituras consecutivas) |
| **Alertas confirmados no trajeto normal** | **0 (zero falsos positivos)** |

---

## 4. Validação e Testes Automatizados (Code Freeze)

* **`venv\Scripts\pytest.exe --ignore=backend/tests/test_main.py`** (sandbox): **36/36 aprovados**.
  * [test_alert_engine.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_alert_engine.py) (**7 novos**): *debounce* ($\ge 3$), *engine stall* vs. sentinela `255 km/h`, causas do *Isolation Forest* + fallback sem `.pkl`, zero falsos alertas em `vehicle_data.db` + escala BRT/UTC nos gráficos Altair, persistência do `timestamp` de origem (HTTP e MQTT), rotas `/api/v1/alerts`, `PATCH /api/v1/alerts/{id}/acknowledge` e `/api/v1/diagnostics`, e renderização completa da página `ai_diagnostics.py` no `AppTest`.
  * [test_anomaly_model.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_anomaly_model.py): 5/5 aprovados.
  * [test_data_preparation.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_data_preparation.py): 11/11 aprovados.
  * [test_frontend_and_e2e.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_frontend_and_e2e.py): 10/10 aprovados.
  * [test_mqtt.py](file:///c:/Users/lucas/Documents/OBDII%20Scanner/backend/tests/test_mqtt.py): 3/3 aprovados.
* **`venv\Scripts\pytest.exe backend/tests/test_main.py`** (fora da sandbox no Windows devido ao `socketpair()` do `TestClient`): **4/4 aprovados**.
* **Total geral da suíte no Code Freeze: 40/40 testes aprovados.**
* **`venv\Scripts\ruff.exe check .`**: código de saída `0` (`All checks passed!`).
