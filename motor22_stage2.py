import os
import json
import time
import random
from datetime import datetime
import numpy as np
import pandas as pd
import yfinance as yf
import gspread
from oauth2client.service_account import ServiceAccountCredentials

# ==============================================================================
# MOTOR 22: STAGE 2 / 52-WEEK HIGH BREAKOUT (POSITION SWING 2-6 SEMANAS)
# ==============================================================================

FICHEIRO_SAIDA = "comboio_stage2_temp.txt"
RISCO_BASE_USD = 15.50  # Ajustar conforme o risco base da tua conta


def conectar_sheets():
    creds_json = os.environ.get("GCP_CREDENTIALS")
    sheet_id = os.environ.get("SHEET_ID")
    if not creds_json or not sheet_id:
        return None
    creds_dict = json.loads(creds_json)
    scope = [
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, scope)
    client = gspread.authorize(creds)
    return client.open_by_key(sheet_id)


def obter_regime_macro():
    spy = yf.download("SPY", period="1y", interval="1d", progress=False)
    vix = yf.download("^VIX", period="1mo", interval="1d", progress=False)

    if isinstance(spy.columns, pd.MultiIndex):
        spy.columns = spy.columns.get_level_values(0)
    if isinstance(vix.columns, pd.MultiIndex):
        vix.columns = vix.columns.get_level_values(0)

    close_spy = float(spy["Close"].iloc[-1])
    prev_spy = float(spy["Close"].iloc[-2])
    var_spy = ((close_spy / prev_spy) - 1) * 100
    ema20 = float(spy["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
    sma200 = float(spy["Close"].rolling(200).mean().iloc[-1])
    vix_atual = float(vix["Close"].iloc[-1])

    if close_spy < sma200:
        return {
            "estado": "BAIXISTA",
            "spy": close_spy,
            "ema20": ema20,
            "sma200": sma200,
            "var": var_spy,
            "vix": vix_atual,
            "fator_lote": 0.0,
            "rs_min": 999,
            "autorizado": False,
        }
    elif close_spy < ema20 or vix_atual > 22.0:
        return {
            "estado": "CORRETIVO",
            "spy": close_spy,
            "ema20": ema20,
            "sma200": sma200,
            "var": var_spy,
            "vix": vix_atual,
            "fator_lote": 0.50,
            "rs_min": 85.0,
            "autorizado": True,
        }
    else:
        return {
            "estado": "EXPANSAO",
            "spy": close_spy,
            "ema20": ema20,
            "sma200": sma200,
            "var": var_spy,
            "vix": vix_atual,
            "fator_lote": 1.00,
            "rs_min": 80.0,
            "autorizado": True,
        }


def calcular_atr(df, periodo=14):
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift()).abs()
    low_close = (df["Low"] - df["Close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(periodo).mean()


def gerir_posicoes_ativas(ativas_m22):
    linhas = []
    if not ativas_m22:
        linhas.append("📌 GESTÃO DE POSIÇÕES ATIVAS: Nenhuma posição ativa detetada para este motor.")
        return linhas

    linhas.append("📌 GESTÃO DE POSIÇÕES ATIVAS (POSITION SWING - STAGE 2):")
    for pos in ativas_m22:
        ticker = pos["ticker"]
        qtd = pos["qtd"]
        entrada = pos["entrada"]
        stop_atual = pos["stop"]
        data_entrada = pos.get("data_entrada", "")

        try:
            df = yf.download(ticker, period="6mo", interval="1d", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if df.empty or len(df) < 50:
                continue

            atual = float(df["Close"].iloc[-1])
            sma20 = float(df["Close"].rolling(20).mean().iloc[-1])
            sma50 = float(df["Close"].rolling(50).mean().iloc[-1])
            atr14 = float(calcular_atr(df, 14).iloc[-1])

            risco_inicial = max(entrada - stop_atual, 0.01)
            r_atual = (atual - entrada) / risco_inicial
            pnl_pct = ((atual / entrada) - 1) * 100

            # Trailing Stop Estrutural (Regra de Inércia: o Stop nunca desce)
            novo_stop = stop_atual
            status_gestao = f"⏳ MANTER TENDÊNCIA ({pnl_pct:+.2f}% | {r_atual:+.2f}R)."

            if r_atual >= 3.0:
                candidato_stop = round(sma50 - 0.5 * atr14, 2)
                if candidato_stop > stop_atual:
                    novo_stop = candidato_stop
                    status_gestao = f"🚀 TENDÊNCIA MADURA (+{r_atual:.2f}R)! Subir Trailing Stop (SMA50) para ${novo_stop:.2f}."
            elif r_atual >= 1.5:
                candidato_be = round(max(entrada * 1.002, sma20 - 0.5 * atr14), 2)
                if candidato_be > stop_atual:
                    novo_stop = candidato_be
                    status_gestao = f"🛡️ LUCRO PROTEGIDO (+{r_atual:.2f}R)! Subir Stop (BE / SMA20) para ${novo_stop:.2f}."

            if atual <= stop_atual:
                status_gestao = f"🔴 STOP ATINGIDO (${atual:.2f} <= ${stop_atual:.2f})! Encerrar posição e atualizar Sheets."

            linhas.append(
                f"📌 [ATIVA_M22] {ticker} | Qtd: {qtd} | Entrada: ${entrada:.2f} | Atual: ${atual:.2f} | "
                f"Stop: ${novo_stop:.2f} | SMA20: ${sma20:.2f} | SMA50: ${sma50:.2f} | {status_gestao}"
            )
        except Exception as e:
            linhas.append(f"⚠️ Erro ao auditar posição ativa {ticker}: {e}")

    return linhas


def analisar_ativo_stage2(ticker, nome, setor, rs_score, regime, risco_usd):
    if rs_score < regime["rs_min"]:
        return None

    try:
        df = yf.download(ticker, period="1y", interval="1d", progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        if df.empty or len(df) < 210:
            return None

        close = df["Close"]
        high = df["High"]
        low = df["Low"]
        volume = df["Volume"]

        preco_atual = float(close.iloc[-1])
        if preco_atual < 15.0:
            return None

        vol_medio_50 = float(volume.rolling(50).mean().iloc[-1])
        if vol_medio_50 < 300000:
            return None

        ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
        sma50 = float(close.rolling(50).mean().iloc[-1])
        sma200_series = close.rolling(200).mean()
        sma200 = float(sma200_series.iloc[-1])
        sma200_20d_atras = float(sma200_series.iloc[-21])

        # 1. Alinhamento Stage 2 (Weinstein / Minervini)
        if not (preco_atual > ema20 > sma50 > sma200 and sma200 > sma200_20d_atras):
            return None

        # 2. Proximidade a Máximas de 52 Semanas (dentro de 5% do topo anual)
        max_52w = float(high.rolling(252, min_periods=200).max().iloc[-1])
        dist_52w = ((max_52w - preco_atual) / max_52w) * 100
        if dist_52w > 5.0:
            return None

        # 3. Darvas Box / Base Longa de 20 dias (consolidação limpa <= 14%)
        teto_box_20d = float(high.iloc[-20:].max())
        fundo_box_20d = float(low.iloc[-20:].min())
        amplitude_box_pct = ((teto_box_20d - fundo_box_20d) / teto_box_20d) * 100

        if amplitude_box_pct > 14.0:
            return None

        # O ativo deve estar na metade superior da caixa, pronto para romper o teto
        if preco_atual < (teto_box_20d * 0.965):
            return None

        # Seca de volume recente (últimos 5 dias vs média 50 dias)
        rvol_5d = float(volume.iloc[-5:].mean()) / vol_medio_50
        if rvol_5d > 1.15:
            return None

        # 4. Cálculo de Gatilho, Stop Loss Estrutural e Alvo 3.0R
        atr14 = float(calcular_atr(df, 14).iloc[-1])
        gatilho_compra = round(teto_box_20d + 0.05, 2)

        fundo_10d = float(low.iloc[-10:].min())
        stop_max_atr = gatilho_compra - (2.0 * atr14)
        stop_loss = round(max(fundo_10d - 0.05, stop_max_atr), 2)

        risco_por_acao = gatilho_compra - stop_loss
        if risco_por_acao <= 0 or (risco_por_acao / gatilho_compra) > 0.10:
            return None

        alvo_3r = round(gatilho_compra + (3.0 * risco_por_acao), 2)
        qtd = round(risco_usd / risco_por_acao, 2)
        if qtd <= 0:
            return None

        valor_investir = round(qtd * gatilho_compra, 2)

        return {
            "ticker": ticker,
            "nome": nome,
            "setor": setor,
            "rs_score": rs_score,
            "preco_atual": preco_atual,
            "dist_52w": round(dist_52w, 2),
            "amplitude_box": round(amplitude_box_pct, 2),
            "rvol_5d": round(rvol_5d, 2),
            "gatilho": gatilho_compra,
            "stop": stop_loss,
            "alvo": alvo_3r,
            "qtd": qtd,
            "valor_investir": valor_investir,
        }
    except Exception:
        return None


def executar_motor22():
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    regime = obter_regime_macro()
    risco_usd = round(RISCO_BASE_USD * regime["fator_lote"], 2)

    relatorio = [
        f"⚡ RELATÓRIO DETALHADO - MOTOR 22: STAGE 2 / 52W HIGH BREAKOUT ({agora})",
        "=" * 74,
        f"🌐 Filtro Macro: SPY {regime['estado']} (${regime['spy']:.2f} | EMA20: ${regime['ema20']:.2f} | "
        f"SMA200: ${regime['sma200']:.2f} | VIX: {regime['vix']:.2f}) — RS >= {regime['rs_min']} | Lote {int(regime['fator_lote']*100)}%.",
        f"💰 Risco Configurado por Trade: ${risco_usd:.2f} USD (Base: ${RISCO_BASE_USD:.2f} | Fator: {int(regime['fator_lote']*100)}%)",
        "",
    ]

    wb = conectar_sheets()
    watchlist = []
    ativas_m22 = []

    if wb:
        sheet = wb.sheet1
        registos = sheet.get_all_records()
        for row in registos:
            t = str(row.get("Ticker", "")).strip().upper()
            if not t:
                continue
            estado = str(row.get("Estado", "")).strip().upper()
            if estado == "ATIVA_M22":
                ativas_m22.append({
                    "ticker": t,
                    "qtd": float(row.get("Qtd", 0) or 0),
                    "entrada": float(row.get("Preço Entrada", 0) or 0),
                    "stop": float(row.get("Stop Loss", 0) or 0),
                })
            else:
                rs = float(row.get("RS Score", 0) or 0)
                watchlist.append({
                    "ticker": t,
                    "nome": str(row.get("Nome", t)),
                    "setor": str(row.get("Setor", "Desconhecido")),
                    "rs": rs,
                })

    relatorio.extend(gerir_posicoes_ativas(ativas_m22))
    relatorio.append("-" * 60)

    if not regime["autorizado"]:
        relatorio.append(
            f"🛡️ [MODO DEFENSIVO] Novas entradas Stage 2 bloqueadas hoje (SPY abaixo da SMA200: ${regime['spy']:.2f} < ${regime['sma200']:.2f})."
        )
    else:
        sinais = []
        # Ordenar por RS Score decrescente para priorizar os líderes absolutos
        watchlist.sort(key=lambda x: x["rs"], reverse=True)

        for item in watchlist:
            if item["rs"] < regime["rs_min"]:
                continue
            res = analisar_ativo_stage2(
                item["ticker"], item["nome"], item["setor"], item["rs"], regime, risco_usd
            )
            if res:
                sinais.append(res)
            time.sleep(random.uniform(0.35, 0.75))

        if not sinais:
            relatorio.append("✅ Nenhum ativo em base longa Stage 2 junto às máximas de 52 semanas hoje.")
        else:
            relatorio.append(f"🏔️ NOVOS ALVOS STAGE 2 / DARVAS BOX BREAKOUT ({len(sinais)}):\n")
            for s in sinais[:8]:  # Limita aos 8 melhores líderes por RS Score
                relatorio.append(
                    f"🔹 [{s['ticker']}] - {s['nome']} ({s['setor']})\n"
                    f"- 📊 Contexto Stage 2: Dist. Máx 52W: -{s['dist_52w']}% | Base 20D: {s['amplitude_box']}% | RVOL 5D: {s['rvol_5d']}x\n"
                    f"- ⚙️ Tática: Position Swing (2-6 sem) | Alvo 3.0R | BE +1.5R | Trailing SMA20/SMA50 (Sem Time-Stop)\n"
                    f"- 📋 Tipo de Ordem: BUY STOP (Rompimento do teto da Darvas Box)\n"
                    f"- 🔢 Dados Exatos: Gatilho Compra: ${s['gatilho']} | Stop Loss: ${s['stop']} | Alvo (3.0R): ${s['alvo']}\n"
                    f"- 💰 Dimensionamento: Qtd: {s['qtd']} | Valor a Investir: ~${s['valor_investir']} USD\n"
                    f"- 📈 RS Score Institucional: {s['rs_score']}"
                )
                relatorio.append("-" * 50)

    relatorio.append(
        "\n🔄 LEMBRETE OPERACIONAL: Assim que uma ordem Buy Stop for executada na corretora, altera o estado "
        "no Google Sheets para 'ATIVA_M22' para iniciar o rastreio longo pela SMA20/SMA50 sem Time-Stop."
    )

    with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
        f.write("\n".join(relatorio))

    print("\n".join(relatorio))


if __name__ == "__main__":
    executar_motor22()
