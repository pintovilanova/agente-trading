# ===================================================================================
# SISTEMA DE TRADING INSTITUCIONAL - MOTOR 25: AUDITOR DEMO (SHADOW PORTFOLIO)
# ===================================================================================
# Guarda automaticamente as propostas diárias dos motores e audita diariamente:
# - Evolução do preço (PnL em % e R flutuante + histórico diário por vela)
# - Quais ativaram, bateram Take Profit, Stop Loss ou Time-Stop (4 dias úteis)
# - Filtro anti-duplicados por (motor, ticker)
# - Trava por data (ultima_auditoria) para evitar contagem dupla no mesmo dia
# - Retenção automática (todos os abertos + últimos 500 fechados)
# - Win Rate por Motor, Ranking por Empresa e Selos de Histórico
# ===================================================================================

import os
import re
import json
import pandas as pd
import yfinance as yf
from datetime import datetime
from zoneinfo import ZoneInfo
import warnings
warnings.filterwarnings("ignore")

FICHEIRO_LOG = "demo_signals_log.json"
FICHEIRO_SAIDA = "comboio_demo_temp.txt"
DIAS_MAX_DEMO = 4   # Horizonte de avaliação em dias úteis
MAX_FECHADOS = 500  # Limite de registos históricos fechados a manter no JSON

FONTES_SINAIS = [
    ("comboio_vcp_temp.txt", "M07_VCP"),
    ("comboio_carver_temp.txt", "M08_CARVER"),
    ("comboio_holygrail_temp.txt", "M10_HOLYGRAIL"),
    ("comboio_rsi_rebound_temp.txt", "M17_RSI_DROP"),
    ("comboio_squeeze_temp.txt", "M19_SQUEEZE"),
    ("comboio_pullback_temp.txt", "M20_PULLBACK"),
    ("comboio_confluencia_temp.txt", "M21_SNIPER"),
    ("comboio_stage2_temp.txt", "M22_STAGE2"),
    ("comboio_bollinger_temp.txt", "M23_BOLLINGER"),
    ("comboio_rs_divergence_temp.txt", "M24_RS_DIV"),
]


def carregar_log():
    if os.path.exists(FICHEIRO_LOG):
        try:
            with open(FICHEIRO_LOG, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def guardar_log(registos):
    with open(FICHEIRO_LOG, "w", encoding="utf-8") as f:
        json.dump(registos, f, indent=2, ensure_ascii=False)


def extrair_sinais_do_dia(data_str):
    novos = []
    padrao_ticker = re.compile(r"🔹\s*\[([A-Z0-9.\-]+)\]")
    padrao_gatilho = re.compile(r"(?:Gatilho Compra|Gatilho na quebra[^:\n]*|Entrada):\s*\$?([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
    padrao_stop = re.compile(r"Stop\s+(?:Loss|Físico)(?:\s*\([^)]*\))?:\s*\$?([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
    padrao_tp = re.compile(r"Alvo(?:\s+(?:TP|Ref))?(?:\s*\([^)]*\))?:\s*\$?([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)

    for ficheiro, motor in FONTES_SINAIS:
        if not os.path.exists(ficheiro):
            continue
        with open(ficheiro, "r", encoding="utf-8") as f:
            texto = f.read()

        blocos = texto.split("--------------------------------------------------")
        for bloco in blocos:
            m_t = padrao_ticker.search(bloco)
            if not m_t:
                continue
            ticker = m_t.group(1).strip().upper()
            m_g = padrao_gatilho.search(bloco)
            m_s = padrao_stop.search(bloco)
            m_tp = padrao_tp.search(bloco)
            if m_g and m_s and m_tp:
                novos.append({
                    "id": f"{data_str}_{motor}_{ticker}",
                    "data_sinal": data_str,
                    "motor": motor,
                    "ticker": ticker,
                    "gatilho": float(m_g.group(1)),
                    "stop": float(m_s.group(1)),
                    "tp": float(m_tp.group(1)),
                    "status": "PENDENTE_DEMO",
                    "dias_decorridos": 0,
                    "ultima_auditoria": None,
                    "preco_atual": None,
                    "pnl_pct_atual": 0.0,
                    "pnl_r_atual": 0.0,
                    "historico_precos": [],
                    "preco_fecho": None,
                    "resultado_r": 0.0,
                    "resultado_pct": 0.0,
                })
    return novos


def auditar_registos(registos, data_hoje_str):
    ativos = [
        r for r in registos
        if r["status"] in ("PENDENTE_DEMO", "ATIVA_DEMO")
        and r["data_sinal"] != data_hoje_str
        and r.get("ultima_auditoria") != data_hoje_str
    ]
    if not ativos:
        return registos

    tickers = sorted(set(r["ticker"] for r in ativos))
    try:
        df_all = yf.download(tickers, period="15d", interval="1d", progress=False, group_by="ticker")
    except Exception as e:
        print(f"[AVISO] Erro ao descarregar preços demo: {e}")
        return registos

    for r in registos:
        if r["status"] not in ("PENDENTE_DEMO", "ATIVA_DEMO"):
            continue
        if r["data_sinal"] == data_hoje_str:
            continue
        # Trava por data: impede contar o mesmo dia útil duas vezes
        if r.get("ultima_auditoria") == data_hoje_str:
            continue

        t = r["ticker"]
        try:
            df = df_all[t] if len(tickers) > 1 else df_all
            df = df.dropna()
            if df.empty:
                continue
            ultima = df.iloc[-1]
            high_h = float(ultima["High"])
            low_h = float(ultima["Low"])
            close_h = float(ultima["Close"])
        except Exception:
            continue

        risco = r["gatilho"] - r["stop"]
        if risco <= 0:
            continue

        r["dias_decorridos"] += 1
        r["ultima_auditoria"] = data_hoje_str
        r["preco_atual"] = round(close_h, 2)
        r.setdefault("historico_precos", [])

        # 1. Verifica ativação do Buy Stop
        if r["status"] == "PENDENTE_DEMO":
            if high_h >= r["gatilho"]:
                r["status"] = "ATIVA_DEMO"
            elif r["dias_decorridos"] >= DIAS_MAX_DEMO:
                r["status"] = "EXPIRADA_DEMO"
                r["historico_precos"].append({
                    "data": data_hoje_str,
                    "close": round(close_h, 2),
                    "pnl_pct": 0.0,
                    "pnl_r": 0.0,
                })
                continue
            else:
                # Ainda pendente: regista apenas o preço de fecho para referência
                r["historico_precos"].append({
                    "data": data_hoje_str,
                    "close": round(close_h, 2),
                    "pnl_pct": 0.0,
                    "pnl_r": 0.0,
                })
                continue

        # 2. Se estiver ativa em modo demo, atualiza PnL flutuante e histórico diário
        if r["status"] == "ATIVA_DEMO":
            pnl_pct = round(((close_h / r["gatilho"]) - 1) * 100, 2)
            pnl_r = round((close_h - r["gatilho"]) / risco, 2)
            r["pnl_pct_atual"] = pnl_pct
            r["pnl_r_atual"] = pnl_r
            r["historico_precos"].append({
                "data": data_hoje_str,
                "close": round(close_h, 2),
                "pnl_pct": pnl_pct,
                "pnl_r": pnl_r,
            })

            # Verifica TP / Stop / Time-Stop
            if low_h <= r["stop"]:
                r["status"] = "LOSS_DEMO"
                r["preco_fecho"] = round(r["stop"], 2)
                r["resultado_r"] = -1.0
                r["resultado_pct"] = round(((r["stop"] / r["gatilho"]) - 1) * 100, 2)
            elif high_h >= r["tp"]:
                r["status"] = "WIN_DEMO"
                r["preco_fecho"] = round(r["tp"], 2)
                r["resultado_r"] = round((r["tp"] - r["gatilho"]) / risco, 2)
                r["resultado_pct"] = round(((r["tp"] / r["gatilho"]) - 1) * 100, 2)
            elif r["dias_decorridos"] >= DIAS_MAX_DEMO:
                r["status"] = "TIME_STOP_DEMO"
                r["preco_fecho"] = round(close_h, 2)
                r["resultado_r"] = pnl_r
                r["resultado_pct"] = pnl_pct

    return registos


def main():
    agora_dt = datetime.now(ZoneInfo("Europe/Lisbon"))
    data_str = agora_dt.strftime("%Y-%m-%d")

    registos = carregar_log()
    ids_existentes = {r["id"] for r in registos}

    # 1. Audita sinais de dias anteriores (respeitando trava ultima_auditoria)
    registos = auditar_registos(registos, data_str)

    # 2. Regista os novos sinais gerados hoje (com filtro anti-duplicados)
    ativos_abertos = {
        (r["motor"], r["ticker"])
        for r in registos
        if r["status"] in ("PENDENTE_DEMO", "ATIVA_DEMO")
    }

    sinais_hoje = extrair_sinais_do_dia(data_str)
    novos = []
    ignorados_dup = 0

    for s in sinais_hoje:
        chave = (s["motor"], s["ticker"])
        if s["id"] in ids_existentes or chave in ativos_abertos:
            ignorados_dup += 1
            continue
        novos.append(s)
        ids_existentes.add(s["id"])
        ativos_abertos.add(chave)

    registos.extend(novos)

    # 3. Limpa histórico antigo: mantém todos os abertos + últimos 500 fechados
    abertos = [r for r in registos if r["status"] in ("PENDENTE_DEMO", "ATIVA_DEMO")]
    fechados_todos = [r for r in registos if r["status"] not in ("PENDENTE_DEMO", "ATIVA_DEMO")]
    if len(fechados_todos) > MAX_FECHADOS:
        fechados_todos = fechados_todos[-MAX_FECHADOS:]
    registos = fechados_todos + abertos

    guardar_log(registos)

    # 4. Gera relatório resumo para o Orquestrador 09
    fechados = [r for r in registos if r["status"] in ("WIN_DEMO", "LOSS_DEMO", "TIME_STOP_DEMO")]
    ativas = [r for r in abertos if r["status"] == "ATIVA_DEMO"]

    linhas = [
        f"🧪 MOTOR 25 - AUDITORIA DEMO / SHADOW PORTFOLIO ({agora_dt.strftime('%d/%m/%Y %H:%M')})",
        "=" * 70,
        f"📥 Novos sinais registados hoje ({DIAS_MAX_DEMO}d úteis): {len(novos)} (Duplicados ignorados: {ignorados_dup})",
        f"🗂️ Histórico retido: {len(abertos)} abertos ({len(ativas)} ativas) | {len(fechados_todos)}/{MAX_FECHADOS} fechados",
        ""
    ]

    # 4.1 Evolução Diária das Posições Ativas em Demo (Mark-to-Market)
    if ativas:
        pnl_r_flutuante = round(sum(r.get("pnl_r_atual", 0.0) for r in ativas), 2)
        verdes = sum(1 for r in ativas if r.get("pnl_r_atual", 0.0) > 0)
        linhas.append(f"📈 POSIÇÕES ATIVAS EM DEMO ({len(ativas)} trades | {verdes} em lucro | Saldo Flutuante: {pnl_r_flutuante:+.2f}R):")
        ativas_ord = sorted(ativas, key=lambda x: x.get("pnl_r_atual", 0.0), reverse=True)
        for r in ativas_ord:
            p_atual = r.get("preco_atual")
            p_str = f"${p_atual:.2f}" if p_atual is not None else "N/D"
            pct = r.get("pnl_pct_atual", 0.0)
            rr = r.get("pnl_r_atual", 0.0)
            icone = "🟢" if rr > 0 else ("🔴" if rr < 0 else "⚪")
            linhas.append(
                f"- {icone} [{r['motor']}] {r['ticker']} (Dia {r['dias_decorridos']}/{DIAS_MAX_DEMO}) | "
                f"Entrada: ${r['gatilho']:.2f} → Atual: {p_str} | "
                f"PnL: {pct:+.2f}% ({rr:+.2f}R) | SL: ${r['stop']:.2f} / TP: ${r['tp']:.2f}"
            )
        linhas.append("")

    if not fechados:
        linhas.append("⏳ Ainda não existem trades demo encerradas (aguardar 3 a 4 dias úteis).")
    else:
        wins = [r for r in fechados if r["resultado_r"] > 0]
        win_rate = round((len(wins) / len(fechados)) * 100, 1)
        r_total = round(sum(r["resultado_r"] for r in fechados), 2)
        linhas.append(f"📊 RESUMO GLOBAL DEMO ({len(fechados)} trades): Win Rate {win_rate}% | Resultado Total: {r_total:+.2f}R")
        linhas.append("\n🏆 DESEMPENHO POR MOTOR:")

        motores = sorted(set(r["motor"] for r in fechados))
        for m in motores:
            rm = [r for r in fechados if r["motor"] == m]
            wm = sum(1 for r in rm if r["resultado_r"] > 0)
            rt = sum(r["resultado_r"] for r in rm)
            linhas.append(f"- {m}: {len(rm)} trades | Win Rate: {wm/len(rm)*100:.0f}% | Saldo: {rt:+.2f}R")

        # Ranking de confiabilidade por empresa
        linhas.append("\n🏢 CONFIABILIDADE POR EMPRESA (SINAIS RECORRENTES):")
        tickers_fechados = sorted(set(r["ticker"] for r in fechados))
        ranking_emp = []
        for t in tickers_fechados:
            rt_list = [r for r in fechados if r["ticker"] == t]
            wins_t = sum(1 for r in rt_list if r["resultado_r"] > 0)
            saldo_r = round(sum(r["resultado_r"] for r in rt_list), 2)
            ranking_emp.append((t, len(rt_list), wins_t, saldo_r))

        ranking_emp.sort(key=lambda x: (x[3], x[2]), reverse=True)
        for t, total, wins_t, saldo_r in ranking_emp[:10]:
            wr = (wins_t / total) * 100
            linhas.append(f"- {t}: {wins_t}/{total} acertos ({wr:.0f}%) | Saldo: {saldo_r:+.2f}R")

        linhas.append("\n📋 ÚLTIMAS TRADES DEMO ENCERRADAS (Janela 3–4 dias):")
        for r in fechados[-15:]:
            res_r = r.get("resultado_r", 0.0)
            if res_r > 0:
                icone = "🟢"
                res_txt = f"**{r['resultado_pct']:+.2f}% ({res_r:+.2f}R)**"
            elif res_r < 0:
                icone = "🔴"
                res_txt = f"{r['resultado_pct']:+.2f}% ({res_r:+.2f}R)"
            else:
                icone = "⚪"
                res_txt = f"{r['resultado_pct']:+.2f}% ({res_r:+.2f}R)"

            status_txt = r["status"]
            if status_txt == "WIN_DEMO":
                status_icon = "✅ WIN_DEMO"
            elif status_txt == "LOSS_DEMO":
                status_icon = "❌ LOSS_DEMO"
            elif status_txt == "TIME_STOP_DEMO":
                status_icon = "⏱️ TIME_STOP_DEMO"
            else:
                status_icon = status_txt

            linhas.append(
                f"- {icone} [{r['motor']}] {r['ticker']} ({r['data_sinal']}) -> {status_icon} | "
                f"Entrada: ${r['gatilho']:.2f} | Fecho: ${r['preco_fecho']:.2f} | "
                f"{res_txt}"
            )

    # 5. Etiquetas de Histórico & Alertas de Reincidência para os Sinais de Hoje
    if novos:
        linhas.append("\n🏷️ SELOS DE HISTÓRICO DEMO PARA OS SINAIS DE HOJE:")
        for s in novos:
            t = s["ticker"]
            m = s["motor"]

            # Histórico recente do ticker (últimas 5 trades fechadas)
            hist_t = [r for r in fechados if r["ticker"] == t][-5:]
            # Verifica também se existe posição demo aberta agora a perder
            aberta_neg = [
                r for r in ativas
                if r["ticker"] == t and r.get("pnl_r_atual", 0.0) <= -0.5
            ]

            hist_m = [r for r in fechados if r["motor"] == m][-10:]

            # Classificação do Ativo
            if len(hist_t) >= 2:
                wins_t = sum(1 for r in hist_t if r["resultado_r"] > 0)
                losses_t = sum(1 for r in hist_t if r["resultado_r"] < 0)
                wr_t = (wins_t / len(hist_t)) * 100
                saldo_t = sum(r["resultado_r"] for r in hist_t)
                ultimas_2 = [r["resultado_r"] for r in hist_t[-2:]]

                if (len(ultimas_2) == 2 and all(x < 0 for x in ultimas_2)) or saldo_t <= -1.5 or (losses_t >= 2 and wr_t <= 33):
                    selo_t = f"🔴 BLOQUEIO TÁTICO ({losses_t} falhas/{len(hist_t)} | {saldo_t:+.1f}R) -> EVITAR/REDUZIR"
                elif hist_t[-1]["resultado_r"] < 0:
                    selo_t = f"🟠 ALERTA ({wins_t}/{len(hist_t)} | {saldo_t:+.1f}R) -> Última falhou"
                elif wr_t >= 66 and saldo_t > 0:
                    selo_t = f"🟢 HOT ({wr_t:.0f}% | {saldo_t:+.1f}R)"
                else:
                    selo_t = f"⚪ NEUTRO ({wr_t:.0f}% | {saldo_t:+.1f}R)"
            elif aberta_neg:
                p_r = aberta_neg[-1].get("pnl_r_atual", 0.0)
                selo_t = f"🟠 ALERTA (Ativa em Demo a {p_r:+.2f}R)"
            else:
                selo_t = "🟡 NOVO"

            # Selo do Motor
            if len(hist_m) >= 5:
                saldo_m = sum(r["resultado_r"] for r in hist_m)
                selo_m = "⚡ MOTOR QUENTE" if saldo_m > 0 else "❄️ MOTOR FRIO"
            else:
                selo_m = "⏳ MOTOR EM TESTE"

            linhas.append(f"- [{m}] {t}: {selo_t} | {selo_m}")

    # 6. Grava e imprime tudo no comboio_demo_temp.txt
    relatorio = "\n".join(linhas) + "\n"
    with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
        f.write(relatorio)
    print(relatorio)


if __name__ == "__main__":
    main()
