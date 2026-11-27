# Pull Request #13: Hotfix Pós-Code Freeze — Ordenação do Feed de Alertas, Rotulagem de Falsos Positivos (`FALSE_POSITIVE`) e Estabilização da Suíte de Testes

**Projeto:** Central de Análise Veicular Preditiva (IoT)  
**Curso:** Engenharia da Computação — Trabalho de Conclusão de Curso (TCC)  
**Módulo:** Governança de Alertas Preditivos (FastAPI + Streamlit) e Determinismo de Testes Automatizados  
**Commit Associado:** `604f2cd` *(consolidado com PR #12 sobre `09396c6`)*  
**Data:** 27 de Novembro de 2026  
**Autor:** Lucas Praxedes `<praxedes158@gmail.com>`

---

## 1. Resumo Executivo e Motivação

Após a expansão do banco de telemetria real (`vehicle_data.db`) com a coleta de **19/11/2026** (usada junto à coleta de 16/11 no retreinamento do modelo, com `6.851` registros brutos) e a coleta de validação em campo de **25/11/2026**, identificaram-se três melhorias operacionais e de confiabilidade no fluxo de diagnóstico preditivo:

1. **Ordenação do Feed de Alertas Preditivos:** na visão anterior, os alertas eram exibidos por ordem decrescente de timestamp com `Score Isolation Forest` serializado como texto, dificultando a leitura sequencial por `ID` e impossibilitando a ordenação numérica real por qualquer variável operacional (`RPM`, temperatura, velocidade, score ou severidade).
2. **Retroalimentação de Falsos Positivos (`FALSE_POSITIVE`):** havia suporte apenas ao reconhecimento (`ACKNOWLEDGED`), sem uma forma explícita de descartar um alerta como falso positivo para isolar falsos alarmes no SQLite e subsidiar futuras iterações de retreinamento do modelo (ciclo CRISP-DM).
3. **Determinismo da Suíte de Testes:**
   * `test_normal_driving_trip_produces_zero_false_alerts_and_charts_use_utc_brt_scale` consultava diretamente o banco vivo e mutável `vehicle_data.db`, quebrando sempre que novas coletas reais eram adicionadas ao arquivo;
   * `test_format_elapsed_time_omits_zero_leading_units` ainda esperava `"4.2 s"`, divergindo da atualização em `format_elapsed_time()` que passou a exibir segundos inteiros (`"4 s"`).

---

## 2. Arquivos Modificados e Criados

| Arquivo | Status | Descrição Técnica |
| :--- | :---: | :--- |
| [backend/ml/alert_engine.py](../../backend/ml/alert_engine.py) | Modificado | Padronização das constantes `STATUS_ACTIVE`, `STATUS_ACKNOWLEDGED`, `STATUS_FALSE_POSITIVE`, função `dismiss_alert_by_id(db, alert_id)` e preservação de status revisado em episódios contínuos na ingestão online. |
| [backend/main.py](../../backend/main.py) | Modificado | Novo endpoint RESTful `PATCH /api/v1/alerts/{alert_id}/dismiss` (status `FALSE_POSITIVE`, `404` quando inexistente) e documentação do filtro `status=FALSE_POSITIVE` em `GET /api/v1/alerts`. |
| [frontend/telemetry_utils.py](../../frontend/telemetry_utils.py) | Modificado | Adição do cliente HTTP `dismiss_alert(alert_id)`. |
| [frontend/views/ai_diagnostics.py](../../frontend/views/ai_diagnostics.py) | Modificado | Função pura `sort_alerts_dataframe()` (ordenação por todas as 10 colunas, `ID` crescente como padrão, ranking semântico para `Severidade`), tipagem numérica real do `Score Isolation Forest` via `st.column_config.NumberColumn`, barra de classificação com botões **`Reconhecer Alerta`** e **`Desconhecer (Falso)`** e KPI **`Alertas Detectados (Debounce ≥ 3)`** com contador de falsos positivos. |
| [backend/tests/test_alert_engine.py](../../backend/tests/test_alert_engine.py) | Modificado | Novo teste `test_alerts_table_sorting_by_all_columns`, cobertura de `PATCH /api/v1/alerts/{id}/dismiss` (`FALSE_POSITIVE`, `404`, preservação em `/diagnostics`, continuidade de episódio online sem duplicar alerta e botões no `AppTest`), e desacoplamento de `test_normal_driving_trip_produces_zero_false_alerts_and_charts_use_utc_brt_scale` para uma sequência determinística de condução nominal. |
| [backend/tests/test_frontend_and_e2e.py](../../backend/tests/test_frontend_and_e2e.py) | Modificado | Alinhamento de `test_format_elapsed_time_omits_zero_leading_units` ao formato inteiro (`"4 s"`) e isolamento HTTP (`fetch_alerts` e `fetch_diagnostics` mockados + `timeout=15`) em `test_new_views_render_cleanly_in_streamlit`. |
| [docs/README.md](../README.md) | Modificado | Atualização do commit do PR #11 (`5ec418c`) e indexação do PR #13. |

---

## 3. Detalhamento Técnico

### 3.1. Ciclo de Vida de Classificação de Alertas (Feedback Loop CRISP-DM)
Cada alerta persistido na tabela `alerts` passa a suportar três estados explícitos em `Alert.status`:

| Estado (`status`) | Endpoint RESTful | Ação no Dashboard | Papel Operacional e no Modelo |
| :--- | :--- | :--- | :--- |
| `ACTIVE` | Criado por `alert_engine.py` | Exibido no feed e no banner de alerta em `live.py` | Evento pendente de revisão humana. |
| `ACKNOWLEDGED` | `PATCH /api/v1/alerts/{id}/acknowledge` | Botão **`Reconhecer Alerta`** | Anomalia confirmada e ciente pelo operador. |
| `FALSE_POSITIVE` | `PATCH /api/v1/alerts/{id}/dismiss` | Botão **`Desconhecer (Falso)`** | Falso alarme rotulado no SQLite (`GET /api/v1/alerts?status=FALSE_POSITIVE`), preservado entre recargas de `/api/v1/diagnostics` e na continuidade do mesmo episódio online para análise e retreinamento. |

### 3.2. Ordenação Determinística do Feed de Alertas
* A função `sort_alerts_dataframe()` em [ai_diagnostics.py](../../frontend/views/ai_diagnostics.py#L110-L143) aceita qualquer coluna de `ALERTS_TABLE_COLUMNS` em ordem crescente ou decrescente (`mergesort` estável com desempate por `ID`).
* A coluna **`Severidade`** aplica mapeamento semântico (`MÉDIA = 1 < ALTA = 2 < CRÍTICA = 3`), evitando a ordenação alfabética incorreta (`ALTA < CRÍTICA < MÉDIA`).
* **`Score Isolation Forest`** é mantido como `float64` (exibido com `format="%.3f"`), garantindo ordenação numérica correta tanto nos seletores quanto ao clicar diretamente nos cabeçalhos do `st.dataframe`.
* O seletor de classificação abaixo da tabela respeita exatamente a mesma ordem exibida no feed e inclui todos os alertas do recorte com indicação do `[STATUS]`, permitindo reclassificações diretas.

### 3.3. Isolamento dos Testes Automatizados
* `test_normal_driving_trip_produces_zero_false_alerts_and_charts_use_utc_brt_scale` deixou de ler o banco mutável `vehicle_data.db` e passou a avaliar uma sequência determinística de 12 leituras de condução nominal (`945–2400 RPM`, `85–87 °C`, `0–48 km/h`), garantindo reprodutibilidade independente de novas rodagens em campo.

---

## 4. Validação e Testes Automatizados

* **`venv\Scripts\pytest.exe`** (suíte completa, incluindo `test_main.py`): **42/42 testes aprovados (`100 %`)**.
  * [test_alert_engine.py](../../backend/tests/test_alert_engine.py): 8/8 aprovados.
  * [test_anomaly_model.py](../../backend/tests/test_anomaly_model.py): 5/5 aprovados.
  * [test_data_preparation.py](../../backend/tests/test_data_preparation.py): 11/11 aprovados.
  * [test_frontend_and_e2e.py](../../backend/tests/test_frontend_and_e2e.py): 11/11 aprovados.
  * [test_main.py](../../backend/tests/test_main.py): 4/4 aprovados.
  * [test_mqtt.py](../../backend/tests/test_mqtt.py): 3/3 aprovados.
* **`venv\Scripts\ruff.exe check .`**: código de saída `0` (`All checks passed!`).
