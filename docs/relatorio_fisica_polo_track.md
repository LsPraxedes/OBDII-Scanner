# Relatório Técnico de Física Automotiva: Volkswagen Polo Track 1.0 MPI

Este relatório consolida os cálculos cinemáticos e dinâmicos de aceleração, força de tração e escalonamento de marchas do **Volkswagen Polo Track 1.0 MPI** (câmbio manual MQ200 de 5 marchas), comparando os dados oficiais de fábrica com a física aplicada à transmissão e à pista.

---

## 1. Parâmetros da Ficha Técnica Oficial

| Parâmetro | Valor (Etanol) | Valor (Gasolina) | Unidade / Referência |
| :--- | :--- | :--- | :--- |
| **Potência Máxima** | 84 cv a 6.450 rpm | 77 cv a 6.450 rpm | Motor 1.0 12V EA211 (3 cilindros) |
| **Torque Máximo ($T_{\text{motor}}$)** | 10,3 kgfm (101 Nm) a 3.000 rpm | 9,6 kgfm (94 Nm) a 4.000 rpm | Sistema Internacional (SI) |
| **Tempo 0 a 100 km/h ($\Delta t$)** | 13,4 s | 13,8 s | Dado oficial Volkswagen |
| **Massa em Ordem de Marcha ($m$)** | 1.054 kg | 1.054 kg | Veículo vazio pronto para rodar |
| **Pneus e Rodas** | 185/65 R15 | 185/65 R15 | Raio dinâmico ($r_d$) $\approx$ 0,3014 m |
| **Relação 1ª / 2ª / 3ª Marchas** | 4,167 / 2,263 / 1,519 | 4,167 / 2,263 / 1,519 | Câmbio manual MQ200 |
| **Relação do Diferencial ($i_{\text{dif}}$)** | 4,929:1 | 4,929:1 | Redução final |
| **Eficiência da Transmissão ($\eta$)** | 90% (0,90) | 90% (0,90) | Estimativa padrão tração dianteira |

---

## 2. Aceleração Média no Teste de 0 a 100 km/h

Para encontrar a aceleração escalar média ($a_m$), utiliza-se a **função horária da velocidade** ($v = v_0 + a \cdot t$), convertendo 100 km/h para metros por segundo ($100 \div 3,6 = 27,78\text{ m/s}$). A equação do "Sorvetão" ($\Delta S = v_0 t + \frac{at^2}{2}$) é aplicada na etapa seguinte para estimar a distância de pista necessária.

### Equações Utilizadas

* **Aceleração Média:** $a_m = \frac{\Delta v}{\Delta t}$
* **Força Resultante Média:** $F_R = m \cdot a_m$
* **Distância Teórica Percorrida:** $\Delta S = \frac{a_m \cdot t^2}{2}$

### Resultados Comparativos (0 a 100 km/h)

| Grandeza Física | Etanol (84 cv) | Gasolina (77 cv) | Diferença Percentual |
| :--- | :--- | :--- | :--- |
| **Aceleração Média ($a_m$)** | **2,07 m/s²** | **2,01 m/s²** | +3,0% no etanol |
| **Força G Média Longitudinal** | **0,21 G** | **0,20 G** | +3,0% no etanol |
| **Força Resultante Média ($F_R$)** | **2.185 N** | **2.122 N** | +63 N no etanol |
| **Distância Estimada ($\Delta S$)** | **186,1 m** | **191,7 m** | -5,6 m no etanol |

---

## 3. Aceleração Instantânea Máxima e Degrau das Marchas

Diferente da média até 100 km/h, a aceleração instantânea máxima ocorre no **pico de torque do motor** em cada marcha, antes que o arrasto aerodinâmico e a inércia rotacional consumam energia significativa.

### Metodologia de Cálculo Mecânico

1. **Torque na Roda:** $T_{\text{roda}} = T_{\text{motor}} \times i_{\text{marcha}} \times i_{\text{dif}} \times \eta$
2. **Força de Tração no Solo:** $F_T = \frac{T_{\text{roda}}}{r_d}$
3. **Aceleração Máxima Teórica:** $a_{\text{max}} = \frac{F_T}{m}$

### Escalonamento de 1ª a 3ª Marcha (Etanol — 101 Nm)

| Marcha | Relação ($i_m$) | Multiplicação Total | Torque nas Rodas | Força de Tração ($F_T$) | Aceleração Máxima ($a_{\text{max}}$) | Força G | Queda em relação à marcha anterior |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **1ª Marcha** | 4,167:1 | 20,54x | 1.867 Nm | 6.195 N | **5,88 m/s²** | **0,60 G** | — |
| **2ª Marcha** | 2,263:1 | 11,15x | 1.014 Nm | 3.364 N | **3,19 m/s²** | **0,33 G** | **-45,7%** |
| **3ª Marcha** | 1,519:1 | 7,49x | 681 Nm | 2.258 N | **2,14 m/s²** | **0,22 G** | **-32,9%** |

*(Nota: Com gasolina a 94 Nm, o pico na 1ª marcha é de **5,47 m/s² ou 0,56 G**).*

---

## 4. Destaques e Curiosidades de Engenharia

1. **O "Abismo" entre a 1ª e a 2ª Marcha (-45,7%):**
   A 1ª marcha do Polo Track possui relação curta (4,167:1) e diferencial reduzido (4,929:1), multiplicando o torque do motor em mais de **20 vezes** para compensar a baixa cilindrada (1.0 aspirado) em saídas de rampa. Ao engatar a 2ª marcha, o empuxo cai quase pela metade.

2. **Pico Instantâneo vs. Média Geral (Quase 3x maior):**
   Embora a aceleração média de 0 a 100 km/h seja modesta (**0,21 G**), o pico teórico na 1ª marcha atinge **0,60 G** — quase o triplo da média. Na prática, a transferência de peso para o eixo traseiro alivia a tração dianteira e limita o pico real entre **0,45 G e 0,52 G** antes da atuação do controle de tração.

3. **O Efeito da Gravidade Relativa (13,4 s $\approx$ Queda Livre):**
   Se o Polo Track fosse solto em queda livre vertical (aceleração da gravidade $g = 9,81\text{ m/s}^2$, sem resistência do ar), ele atingiria 100 km/h em apenas **2,83 segundos** e percorreria **39,3 metros** — quase cinco vezes mais rápido do que na horizontal.

4. **O Impacto Real do Peso do Motorista:**
   Em carros 1.0 leves (1.054 kg), cada quilo extra altera proporcionalmente a aceleração ($a = F/m$). Adicionar um motorista de 80 kg e meio tanque de combustível (+100 kg no total) aumenta a massa em **9,5%**, derrubando a aceleração teórica máxima da 1ª marcha de **5,88 m/s²** para **5,36 m/s²**.

5. **Tempo Morto nas Trocas de Marcha:**
   Durante os ~0,4 s em que a embreagem é acionada para passar da 1ª para a 2ª marcha, o torque nas rodas zera. Nesse breve intervalo, o atrito de rolamento e o arrasto do ar geram uma desaceleração momentânea de cerca de **-0,4 m/s²**, consumindo quase 1 segundo inteiro do tempo total de 0 a 100 km/h apenas nas duas trocas necessárias (1ª$\rightarrow$2ª e 2ª$\rightarrow$3ª).
