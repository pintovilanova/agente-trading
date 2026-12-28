# ===================================================================================
# SISTEMA DE TRADING INSTITUCIONAL - MOTOR 25: AUDITOR DEMO (SHADOW PORTFOLIO)
# ===================================================================================
# Guarda automaticamente as propostas diárias dos motores e audita, ao fim de
# 3 a 4 dias úteis, quais ativaram, bateram Take Profit, Stop Loss ou Time-Stop.
# Inclui Win Rate por Motor, Ranking por Empresa e Selos de Histórico.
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
DIAS_MAX_DEMO = 4  # Horizonte de avaliação em dias úteis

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
                    "preco_fecho": None,
                    "resultado_r": 0.0,
                    "resultado_pct": 0.0,
                })
    return novos


def auditar_registos(registos, data_hoje_str):
    ativos = [r for r in registos if r["status"] in ("PENDENTE_DEMO", "ATIVA_DEMO")]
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

        # 1. Verifica ativação do Buy Stop
        if r["status"] == "PENDENTE_DEMO":
            if high_h >= r["gatilho"]:
                r["status"] = "ATIVA_DEMO"
            elif r["dias_decorridos"] >= DIAS_MAX_DEMO:
                r["status"] = "EXPIRADA_DEMO"
                continue

        # 2. Se estiver ativa em modo demo, verifica TP / Stop / Time-Stop
        if r["status"] == "ATIVA_DEMO":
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
                r["resultado_r"] = round((close_h - r["gatilho"]) / risco, 2)
                r["resultado_pct"] = round(((close_h / r["gatilho"]) - 1) * 100, 2)

    return registos


def main():
    agora_dt = datetime.now(ZoneInfo("Europe/Lisbon"))
    data_str = agora_dt.strftime("%Y-%m-%d")

    registos = carregar_log()
    ids_existentes = {r["id"] for r in registos}

    # 1. Audita sinais de dias
