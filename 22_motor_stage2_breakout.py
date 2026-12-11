# ===================================================================================
# SISTEMA DE TRADING INSTITUCIONAL - MOTOR 22: STAGE 2 / 52W HIGH BREAKOUT
# ===================================================================================
# Descrição Geral:
# Modelo de Position Swing (2 a 6 semanas) baseado em Stan Weinstein / Darvas Box:
# 1. Filtro de Mercado (SPY + ^VIX) — bloqueado em regime baixista (< SMA200)
# 2. Força Relativa de Elite (RS Score >= 80 Expansão | >= 85 Cautela / Corretivo)
# 3. Tendência Primária Stage 2 (Preço > EMA 20 > SMA 50 > SMA 200 ascendente)
# 4. Base Longa / Darvas Box (20D com amplitude <= 14%) dentro de 5% da Máxima 52W
# 5. Seca de Volume na Base (RVOL 5D <= 1.15x) + Rompimento via BUY STOP
# Gestão Longa (Sem Time-Stop de 96h): Alvo 3.0R | Break-Even +1.5R | Trailing SMA20/SMA50.
# ===================================================================================

import pandas as pd
import yfinance as yf
import pandas_ta as ta
import numpy as np
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import sys
import os
import requests
import smtplib
import time
import random
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import json
import warnings
warnings.filterwarnings("ignore")

# ===================================================================
# BYPASS SESSÃO YAHOO FINANCE (PARA GITHUB ACTIONS)
# ===================================================================
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
})

from F01_notificador_telegram import enviar_alerta

# ===================================================================
# 0. TRAVA DE FIM DE SEMANA
# ===================================================================
dia_da_semana = datetime.now(ZoneInfo("Europe/Lisbon")).weekday()
if dia_da_semana >= 5:
    print("[INFO] Fim de semana detetado. O Motor Stage 2 vai descansar.")
    # sys.exit(0)

# ===================================================================
# 1. CONFIGURAÇÕES E CREDENCIAIS
# ===================================================================
WEBHOOK_URL = os.environ.get('WEBHOOK_URL')
EMAIL_USER = os.environ.get("EMAIL_USER")
EMAIL_PASS = os.environ.get("EMAIL_PASS")

if EMAIL_USER:
    EMAIL_USER = EMAIL_USER.strip()
if EMAIL_PASS:
    EMAIL_PASS = EMAIL_PASS.strip()

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587
FICHEIRO_SAIDA = "comboio_stage2_temp.txt"


def limpar_float(val):
    if val is None:
        return None
    try:
        val_str = str(val).replace(",", ".").strip()
        if val_str == "" or val_str.lower() in ["nan", "n/a", "none"]:
            return None
        return float(val_str)
    except (ValueError, TypeError):
        return None


def parse_data_abertura(data_abertura_str):
    if not data_abertura_str:
        return None
    formatos = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")
    for fmt in formatos:
        try:
            return datetime.strptime(str(data_abertura_str).strip(), fmt).replace(tzinfo=ZoneInfo("Europe/Lisbon"))
        except ValueError:
            continue
    return None


def calcular_dias_uteis(data_abertura_str):
    """Calcula quantos dias úteis (seg-sex) passaram desde a data na Coluna A."""
    dt_inicio = parse_data_abertura(data_abertura_str)
    if dt_inicio is None:
        return None
    dt_agora = datetime.now(ZoneInfo("Europe/Lisbon"))
    dias_uteis = 0
    cursor = dt_inicio
    while cursor.date() < dt_agora.date():
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            dias_uteis += 1
    return dias_uteis


def obter_preco_tempo_real(ticker_str, fallback_close):
    try:
        t = yf.Ticker(ticker_str, session=session)
        fast = t.fast_info
        for attr in ('pre_market_price', 'post_market_price', 'last_price'):
            val = getattr(fast, attr, None)
            if val is not None and not np.isnan(val) and float(val) > 0:
                return round(float(val), 2)
    except Exception:
        pass
    return round(float(fallback_close), 2)


def obter_setor_yf(ticker):
    try:
        t = yf.Ticker(ticker, session=session)
        setor = t.info.get('sector')
        return setor if setor else "Desconhecido"
    except Exception:
        return "Desconhecido"


# ===================================================================
# 2. FILTRO GERAL DE MERCADO (S&P 500 + VIX) PARA POSITION SWING
# ===================================================================
def verificar_regime_mercado():
    regime_default = {
        "autorizado": True,
        "modo": "EXPANSAO",
        "tp_mult": 3.0,
        "rs_min": 80.0,
        "fator_risco": 1.0,
        "msg": "Dados SPY insuficientes (autorizado por defeito em modo Expansão)."
    }
    try:
        df_spy = yf.download("SPY", period="1y", interval="1d", progress=False, session=session)
        if df_spy.empty or len(df_spy) < 200:
            return regime_default
        if isinstance(df_spy.columns, pd.MultiIndex):
            df_spy.columns = df_spy.columns.droplevel(1)

        close_hoje = float(df_spy['Close'].iloc[-1])
        close_ontem = float(df_spy['Close'].iloc[-2])
        ema20 = float(df_spy['Close'].ewm(span=20, adjust=False).mean().iloc[-1])
        sma200 = float(df_spy['Close'].rolling(200).mean().iloc[-1])
        var_dia = ((close_hoje - close_ontem) / close_ontem) * 100

        vix_atual = None
        try:
            df_vix = yf.download("^VIX", period="5d", interval="1d", progress=False, session=session)
            if not df_vix.empty:
                if isinstance(df_vix.columns, pd.MultiIndex):
                    df_vix.columns = df_vix.columns.droplevel(1)
                vix_atual = float(df_vix['Close'].iloc[-1])
        except Exception:
            pass

        tag_vix = f" | VIX: {vix_atual:.2f}" if vix_atual is not None else ""

        if var_dia <= -2.00:
            return {
                "autorizado": False,
                "modo": "QUEDA_DIARIA",
                "tp_mult": 2.5,
                "rs_min": 85.0,
                "fator_risco": 0.0,
                "msg": f"SPY em queda forte hoje ({var_dia:.2f}% <= -2.00%){tag_vix}. Entradas Stage 2 bloqueadas."
            }
        if vix_atual is not None and vix_atual > 30.0:
            return {
                "autorizado": False,
                "modo": "PANICO_VIX",
                "tp_mult": 2.5,
                "rs_min": 85.0,
                "fator_risco": 0.0,
                "msg": f"VIX elevado ({vix_atual:.2f} > 30.00). Entradas Stage 2 bloqueadas."
            }
        if close_hoje < sma200:
            return {
                "autorizado": False,
                "modo": "BAIXISTA",
                "tp_mult": 2.5,
                "rs_min": 90.0,
                "fator_risco": 0.0,
                "msg": f"SPY abaixo da SMA200 (${close_hoje:.2f} < ${sma200:.2f}{tag_vix}) — Position Swings Stage 2 bloqueados em regime baixista."
            }

        if close_hoje < ema20 or (vix_atual is not None and vix_atual > 23.0):
            return {
                "autorizado": True,
                "modo": "CORRETIVO_SELETIVO",
                "tp_mult": 2.5,
                "rs_min": 85.0,
                "fator_risco": 0.50,
                "msg": (
                    f"SPY em consolidação/cautela (${close_hoje:.2f} - EMA20: ${ema20:.2f} - SMA200: ${sma200:.2f}{tag_vix}) — "
                    f"Stage 2 Seletivo: apenas líderes RS >= 85 - TP 2.5R - Lote 50%."
                )
            }

        return {
            "autorizado": True,
            "modo": "EXPANSAO",
            "tp_mult": 3.0,
            "rs_min": 80.0,
            "fator_risco": 1.0,
            "msg": (
                f"SPY em tendência (${close_hoje:.2f} > EMA20 ${ema20:.2f} > SMA200 ${sma200:.2f} - "
                f"Var: {var_dia:+.2f}%{tag_vix}) — RS >= 80 - TP 3.0R - Lote 100%."
            )
        }
    except Exception as e:
        print(f"[AVISO] Falha ao verificar filtro SPY: {e}")
        regime_default["msg"] = f"Aviso SPY: {e}"
        return regime_default


# ===================================================================
# 3. FUNÇÕES DE REDE E CARGA DE DADOS
# ===================================================================
def buscar_dados_completos():
    print("A carregar Watchlist, Posições Ativas e Configs a partir do Google Sheets...")
    if not WEBHOOK_URL:
        return [], {}, {}
    try:
        url_alvo = WEBHOOK_URL if "?" in WEBHOOK_URL else f"{WEBHOOK_URL}?aba=Analise Compra"
        resp = requests.get(url_alvo, timeout=20)
        if resp.status_code == 200:
            dados = resp.json()
            if isinstance(dados, dict):
                return (
                    dados.get("ativos", []),
                    dados.get("posicoesAtivas", {}) or dados.get("posicoes", {}),
                    dados.get("configs", {}),
                )
        return [], {}, {}
    except Exception as e:
        print(f"[ERRO CRÍTICO] Sheets: {e}")
        return [], {}, {}


def enviar_email(conteudo):
    print("\nA enviar relatório detalhado do Motor 22 por e-mail...")
    if not EMAIL_USER or not EMAIL_PASS:
        return False
    msg = MIMEMultipart()
    msg['From'] = EMAIL_USER
    msg['To'] = EMAIL_USER
    msg['Subject'] = f"🏔️ tradingRelatorioIA US - MOTOR 22 STAGE 2 / 52W HIGH ({datetime.now(ZoneInfo('Europe/Lisbon')).strftime('%d/%m/%Y')})"
    msg.attach(MIMEText(conteudo, 'plain', 'utf-8'))

    for tentativa in range(3):
        try:
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15)
            server.starttls()
            server.login(EMAIL_USER, EMAIL_PASS)
            server.sendmail(EMAIL_USER, EMAIL_USER, msg.as_string())
            server.quit()
            return True
        except Exception:
            if tentativa < 2:
                time.sleep(5)
    return False


ativos_sheets, posicoes_ativas_dict, configs_dict = buscar_dados_completos()
regime_macro = verificar_regime_mercado()

capital = limpar_float(configs_dict.get("CAPITAL_TOTAL_CONTA")) or 10400.00
pct_risco = (
    limpar_float(configs_dict.get("RISCO_POR_TRADE"))
    or limpar_float(configs_dict.get("RISCO_SWING_PCT"))
    or 0.0025
)
risco_fixo_usd = limpar_float(configs_dict.get("RISCO_MAXIMO_USD"))

risco_base_usd = risco_fixo_usd if (risco_fixo_usd and risco_fixo_usd > 0) else (capital * pct_risco)
vol_diaria_usd = round(risco_base_usd * regime_macro["fator_risco"], 2) if regime_macro["autorizado"] else 0.0

print(f"[CONFIG] Capital Total: ${capital:,.2f} - Risco Base: ${risco_base_usd:,.2f} - Risco Ajustado ({regime_macro['modo']}): ${vol_diaria_usd:,.2f} USD")
print(f"[MACRO] {regime_macro['msg']}\n")

mapa_setores_watchlist = {}
for item in ativos_sheets:
    t_item = str(item.get("ticker", "")).strip().upper().replace(".", "-")
    s_item = str(item.get("setor") or item.get("setorAtivo") or item.get("sector") or "").strip()
    if t_item and s_item and s_item.lower() not in ["desconhecido", "n/a", "none", "#n/a"]:
        mapa_setores_watchlist[t_item] = s_item

tickers_ativos_set = set()
setores_ocupados = set()
for chave_pos, info in posicoes_ativas_dict.items():
    if isinstance(info, dict) and str(info.get("status", "")).strip().upper().startswith("ATIVA"):
        t_pos = "AI" if chave_pos.lower() in ["c3.ai", "c3"] else chave_pos.strip().upper().replace(".", "-")
        tickers_ativos_set.add(t_pos)
        setor_pos = str(info.get("setor") or mapa_setores_watchlist.get(t_pos, "")).strip()
        if setor_pos and setor_pos.lower() not in ["desconhecido", "n/a", "none", "#n/a"]:
            setores_ocupados.add(setor_pos.lower())


# ===================================================================
# 3B. AUDITAR POSIÇÕES EM CARTEIRA (ATIVA_M22 — POSITION SWING LONGO)
# ===================================================================
bloco_posicoes_ativas = ""
alerta_gestao_urgente = False
qtd_posicoes_auditadas = 0


def obter_dados_posicao_m22(ticker, dt_abertura=None):
    preco_atual = 0.0
    atr_atual = 0.0
    sma20_atual = 0.0
    sma50_atual = 0.0
    maxima_desde_abertura = 0.0

    try:
        df_pos = yf.download(ticker, period="6mo", interval="1d", progress=False, session=session)
        if not df_pos.empty:
            if isinstance(df_pos.columns, pd.MultiIndex):
                df_pos.columns = df_pos.columns.droplevel(1)
            df_pos = df_pos.dropna(subset=['Close', 'High', 'Low'])
            if len(df_pos) >= 50:
                df_pos.ta.atr(length=14, append=True)
                cols_atr = [c for c in df_pos.columns if str(c).startswith('ATRr_') or str(c).startswith('ATR_')]
                if cols_atr:
                    atr_atual = round(float(df_pos[cols_atr[0]].iloc[-1]), 2)
                preco_atual = round(float(df_pos['Close'].iloc[-1]), 2)
                sma20_atual = round(float(df_pos['Close'].rolling(20).mean().iloc[-1]), 2)
                sma50_atual = round(float(df_pos['Close'].rolling(50).mean().iloc[-1]), 2)
    except Exception as e:
        print(f"[AVISO] Falha ao obter dados diários para {ticker}: {e}")

    try:
        df_intra = yf.download(ticker, period="5d", interval="1m", prepost=True, progress=False, session=session)
        if not df_intra.empty:
            if isinstance(df_intra.columns, pd.MultiIndex):
                df_intra.columns = df_intra.columns.get_level_values(0)
            df_intra = df_intra.dropna(subset=['Close', 'High'])
            if not df_intra.empty:
                ultimo_rt = float(df_intra['Close'].iloc[-1])
                if ultimo_rt > 0:
                    preco_atual = round(ultimo_rt, 2)
                if dt_abertura is not None:
                    idx_lisbon = df_intra.index.tz_convert("Europe/Lisbon") if df_intra.index.tzinfo else df_intra.index.tz_localize("UTC").tz_convert("Europe/Lisbon")
                    df_pos_abertura = df_intra[idx_lisbon >= dt_abertura]
                    if not df_pos_abertura.empty:
                        maxima_desde_abertura = round(float(df_pos_abertura['Close'].max()), 2)
    except Exception as e:
        print(f"[AVISO] Falha ao extrair intraday para {ticker}: {e}")

    if preco_atual <= 0:
        preco_atual = obter_preco_tempo_real(ticker, 0.0)

    maxima_efetiva = max(maxima_desde_abertura, preco_atual)
    return preco_atual, atr_atual, sma20_atual, sma50_atual, maxima_efetiva


for chave_pos, info in posicoes_ativas_dict.items():
    if not isinstance(info, dict):
        continue
    status = str(info.get("status", "")).strip().upper()

    if status == "ATIVA_M22":
        qtd_posicoes_auditadas += 1
        try:
            ticker = "AI" if chave_pos.lower() in ["c3.ai", "c3"] else chave_pos.strip().upper().replace(".", "-")
            if ticker == "BRK-A":
                ticker = "BRK-B"

            data_abertura = info.get("dataAbertura", "")
            dt_abertura = parse_data_abertura(data_abertura)
            dias_uteis = calcular_dias_uteis(data_abertura)
            tag_tempo = f" - {dias_uteis}d úteis" if dias_uteis is not None else ""

            preco_atual, atr_calc, sma20, sma50, maxima_efetiva = obter_dados_posicao_m22(ticker, dt_abertura)

            stop = limpar_float(info.get("stopAtual")) or limpar_float(info.get("stopLoss")) or 0.0
            entrada = limpar_float(info.get("precoEntrada")) or preco_atual

            if preco_atual == 0.0:
                preco_atual = entrada
                maxima_efetiva = entrada

            if stop <= 0 and atr_calc > 0 and entrada > 0:
                stop = round(entrada - (atr_calc * 2.0), 2)

            risco_inicial = entrada - stop if entrada > stop else (atr_calc * 2.0 if atr_calc > 0 else 0.0)
            r_atual = ((preco_atual - entrada) / risco_inicial) if risco_inicial > 0 else 0.0
            r_maximo = ((maxima_efetiva - entrada) / risco_inicial) if risco_inicial > 0 else 0.0

            tp_sheets = (
                limpar_float(info.get("alvoTp"))
                or limpar_float(info.get("takeProfit"))
                or limpar_float(info.get("alvo_tp"))
                or 0.0
            )
            alvo_tp = tp_sheets if tp_sheets > (entrada * 1.01) else (round(entrada + risco_inicial * regime_macro["tp_mult"], 2) if risco_inicial > 0 else 0.0)
            label_alvo = f"${alvo_tp}" if alvo_tp > 0 else "Trailing SMA50"
            qtd = info.get("quantidade", "N/A")

            novo_stop = stop
            if r_maximo >= 3.0 and sma50 > 0:
                candidato_sma50 = round(sma50 - (0.5 * atr_calc), 2)
                if candidato_sma50 > novo_stop:
                    novo_stop = candidato_sma50
            elif r_maximo >= 1.5:
                be_minimo = round(entrada * 1.002, 2)
                candidato_sma20 = round(sma20 - (0.5 * atr_calc), 2) if sma20 > 0 else be_minimo
                candidato_protecao = max(be_minimo, candidato_sma20)
                if candidato_protecao > novo_stop:
                    novo_stop = candidato_protecao

            if stop > 0 and preco_atual <= stop:
                acao = f"🚨 STOP LOSS ATINGIDO (${stop})! Recomendado LIQUIDAR POSIÇÃO (LOSS)."
                alerta_gestao_urgente = True
            elif novo_stop > stop and preco_atual > entrada:
                patamar_label = "+3.0R (Trailing SMA50)" if r_maximo >= 3.0 else "+1.5R (BE / SMA20)"
                acao = f"🛡️ SUBIR TRAILING STOP{tag_tempo} [{patamar_label}]: Alterar Stop de ${stop} para **${novo_stop}** - Alvo Ref: {label_alvo}."
                alerta_gestao_urgente = True
            elif alvo_tp > 0 and preco_atual >= alvo_tp:
                acao = f"🎯 ALVO 3.0R ALCANÇADO ({label_alvo})! Podes realizar parcial (50%) e rastrear o resto pela SMA50 (${round(sma50 - 0.5*atr_calc, 2) if sma50 > 0 else novo_stop})."
                alerta_gestao_urgente = True
            else:
                acao = f"⏳ MANTER POSITION SWING ({r_atual:+.2f}R{tag_tempo}). Alvo Ref: {label_alvo} - Stop: ${stop}."

            bloco_posicoes_ativas += (
                f"📌 [{status}] {ticker} ({chave_pos}) - Qtd: {qtd} - Entrada: ${entrada} - "
                f"Atual: ${preco_atual} - {acao}\n"
            )
        except Exception as e:
            print(f"[ERRO] Falha ao auditar posição ativa {chave_pos}: {e}")


# ===================================================================
# 4. MOTOR MATEMÁTICO: STAGE 2 / 52-WEEK HIGH & DARVAS BOX BREAKOUT
# ===================================================================
def analisar_stage2_breakout(ativo_info):
    try:
        rs_score = limpar_float(ativo_info.get("rs_score")) or 0.0
        if rs_score < regime_macro["rs_min"]:
            return None

        ticker = str(ativo_info.get("ticker", "")).strip().upper().replace(".", "-")
        if not ticker or ticker == "#N/A" or ticker == "NONE":
            return None
        if ticker == "BRK-A":
            ticker = "BRK-B"
        if ticker in tickers_ativos_set:
            return None

        nome_empresa = ativo_info.get("nome") or ativo_info.get("nomeEmpresa") or ativo_info.get("name") or "N/A"
        setor = str(
            ativo_info.get("setor")
            or ativo_info.get("setorAtivo")
            or ativo_info.get("sector")
            or ativo_info.get("Setor")
            or ""
        ).strip()

        if setor and setor.lower() not in ["desconhecido", "n/a", "none", "#n/a"] and setor.lower() in setores_ocupados:
            return None

        time.sleep(random.uniform(0.35, 0.85))

        alerta_earnings = "OK"
        try:
            ticker_obj = yf.Ticker(ticker, session=session)
            if not setor or setor.lower() in ["desconhecido", "n/a", "", "none", "#n/a"]:
                setor = ticker_obj.info.get('sector') or obter_setor_yf(ticker)

            calendario = ticker_obj.calendar
            if isinstance(calendario, dict) and 'Earnings Date' in calendario and len(calendario['Earnings Date']) > 0:
                proxima_data = calendario['Earnings Date'][0]
                if hasattr(proxima_data, 'date'):
                    proxima_data = proxima_data.date()
                dias_restantes = (proxima_data - datetime.now(ZoneInfo("Europe/Lisbon")).date()).days
                if 0 <= dias_restantes <= 5:
                    alerta_earnings = f"PERIGO (em {dias_restantes} dias)"
        except Exception:
            if not setor or setor.lower() in ["desconhecido", "n/a", "", "none", "#n/a"]:
                setor = obter_setor_yf(ticker)

        if "PERIGO" in alerta_earnings:
            return None
        if setor and setor.lower() not in ["desconhecido", "n/a", "none", "#n/a"] and setor.lower() in setores_ocupados:
            return None
        if setor and any(termo in setor.lower() for termo in ["real estate", "reit", "mortgage"]):
            return None

        df = pd.DataFrame()
        for _ in range(3):
            try:
                df = yf.download(ticker, period="1y", interval="1d", progress=False, timeout=15, session=session)
                if not df.empty and len(df) >= 220:
                    break
            except Exception:
                time.sleep(2)

        if df.empty or len(df) < 220:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        df = df.dropna(subset=['Close', 'High', 'Low', 'Volume'])
        if len(df) < 220:
            return None

        preco = float(df['Close'].iloc[-1])
        if preco < 15.00:
            return None

        df['EMA_20'] = df['Close'].ewm(span=20, adjust=False).mean()
        df['SMA_50'] = df['Close'].rolling(window=50).mean()
        df['SMA_200'] = df['Close'].rolling(window=200).mean()
        df['Vol_SMA_50'] = df['Volume'].rolling(window=50).mean()

        df.ta.atr(length=14, mamode="rma", append=True)
        col_atr = [c for c in df.columns if str(c).startswith('ATRr_') or str(c).startswith('ATR_')][0]

        df = df.dropna(subset=['EMA_20', 'SMA_50', 'SMA_200', 'Vol_SMA_50', col_atr])
        if len(df) < 25:
            return None

        ultimo = df.iloc[-1]
        ema20 = float(ultimo['EMA_20'])
        sma50 = float(ultimo['SMA_50'])
        sma200 = float(ultimo['SMA_200'])
        sma200_20d_atras = float(df['SMA_200'].iloc[-21])
        vol_sma50 = float(ultimo['Vol_SMA_50'])
        atr14 = float(ultimo[col_atr])

        if vol_sma50 < 300000:
            return None

        # PILAR A: Alinhamento Stage 2
        stage2_alinhado = (preco > ema20 > sma50 > sma200) and (sma200 > sma200_20d_atras)
        if not stage2_alinhado:
            return None

        # PILAR B: Proximidade às Máximas de 52 Semanas (<= 5%)
        max_52w = float(df['High'].rolling(252, min_periods=200).max().iloc[-1])
        dist_52w_pct = ((max_52w - preco) / max_52w) * 100
        if dist_52w_pct > 5.0:
            return None

        # PILAR C: Darvas Box / Base Longa de 20 sessões (amplitude <= 14%)
        teto_box_20d = float(df['High'].iloc[-20:].max())
        fundo_box_20d = float(df['Low'].iloc[-20:].min())
        amplitude_box_pct = ((teto_box_20d - fundo_box_20d) / teto_box_20d) * 100

        perto_do_teto = preco >= (teto_box_20d * 0.965)
        if amplitude_box_pct > 14.0 or not perto_do_teto:
            return None

        # PILAR D: Seca de Volume na Consolidação (últimos 5 dias <= 1.15x média 50D)
        vol_5d = float(df['Volume'].iloc[-5:].mean())
        rvol_5d = vol_5d / vol_sma50 if vol_sma50 > 0 else 0.0
        if rvol_5d > 1.15:
            return None

        # DIMENSIONAMENTO & ORDENS
        preco_rt = obter_preco_tempo_real(ticker, preco)
        entrada_gatilho = round(teto_box_20d * 1.001, 2)

        if preco_rt > entrada_gatilho * 1.025 or preco_rt < preco * 0.985:
            return None

        fundo_10d = float(df['Low'].iloc[-10:].min())
        stop_max_atr = entrada_gatilho - (atr14 * 2.0)
        stop_loss = round(max(fundo_10d * 0.995, stop_max_atr), 2)

        risco = entrada_gatilho - stop_loss
        if risco <= 0 or (risco / entrada_gatilho) > 0.10:
            return None

        tp_mult = regime_macro["tp_mult"]
        alvo_tp = round(entrada_gatilho + (risco * tp_mult), 2)

        qtd_calc = round(vol_diaria_usd / risco, 2)
        if qtd_calc <= 0:
            return None

        val_calc = entrada_gatilho * qtd_calc

        return {
            "ticker": ticker,
            "nome_empresa": nome_empresa,
            "setor": setor,
            "preco_atual": preco_rt,
            "gatilho": entrada_gatilho,
            "stop_loss": stop_loss,
            "alvo_tp": alvo_tp,
            "tp_mult": tp_mult,
            "qtd_acoes": qtd_calc,
            "valor_investir": round(val_calc, 2),
            "dist_52w": round(dist_52w_pct, 2),
            "amplitude_box": round(amplitude_box_pct, 2),
            "rvol_5d": round(rvol_5d, 2),
            "rs_score": rs_score,
        }
    except Exception as e:
        print(f"[ERRO] Falha ao processar ativo {ativo_info.get('ticker')} no M22: {e}")
        return None


# ===================================================================
# 5. EXECUÇÃO PRINCIPAL E RELATÓRIO
# ===================================================================
def executar_motor():
    data_hoje = datetime.now(ZoneInfo("Europe/Lisbon")).strftime("%d/%m/%Y %H:%M")
    tp_mult_label = f"{regime_macro['tp_mult']:.1f}R"

    bloco_texto = (
        f"⚡ RELATÓRIO DETALHADO - MOTOR 22: STAGE 2 / 52W HIGH BREAKOUT ({data_hoje})\n"
        f"==================================================================\n"
        f"🌐 Filtro Macro: {regime_macro['msg']}\n"
        f"💰 Risco Configurado por Trade: ${vol_diaria_usd:,.2f} USD (Base: ${risco_base_usd:,.2f} - Fator: {int(regime_macro['fator_risco']*100)}%)\n\n"
    )

    if bloco_posicoes_ativas:
        bloco_texto += f"📌 GESTÃO DE POSIÇÕES ATIVAS (POSITION SWING):\n{bloco_posicoes_ativas}\n--------------------------------------------------\n\n"
    else:
        bloco_texto += "📌 GESTÃO DE POSIÇÕES ATIVAS: Nenhuma posição ativa detetada para este motor.\n--------------------------------------------------\n\n"

    if not regime_macro["autorizado"]:
        aviso_defensivo = f"🛡️ [MODO DEFENSIVO] Novas entradas Stage 2 bloqueadas hoje ({regime_macro['msg']}).\n"
        print(aviso_defensivo)
        bloco_texto += aviso_defensivo

        with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
            f.write(bloco_texto)

        enviar_email(bloco_texto)

        debug_telegram_ativado = str(configs_dict.get("TELEGRAM_NOTIFICATIONS_DEBUG", "false")).strip().lower() in ["true", "1", "sim", "yes"]
        if debug_telegram_ativado or alerta_gestao_urgente:
            enviar_alerta(f"22 🏔️ *MOTOR 22 (STAGE 2 BREAKOUT)*\n\n🛡️ *MODO DEFENSIVO ATIVO*\n{regime_macro['msg']}")
        return

    candidatos_stage2 = []
    total_analisados = 0

    if ativos_sheets:
        for ativo_info in ativos_sheets:
            if not ativo_info.get("ticker") or ativo_info.get("ticker") == "#N/A":
                continue
            total_analisados += 1
            res = analisar_stage2_breakout(ativo_info)
            if res:
                candidatos_stage2.append(res)

    candidatos_stage2 = sorted(candidatos_stage2, key=lambda k: (k['rs_score'], -k['dist_52w']), reverse=True)
    alertas_stage2 = []
    setores_novos_usados = set()
    for item in candidatos_stage2:
        s_key = item["setor"].lower()
        if s_key not in setores_novos_usados:
            alertas_stage2.append(item)
            if s_key not in ["desconhecido", "n/a", ""]:
                setores_novos_usados.add(s_key)

    if alertas_stage2:
        bloco_texto += f"🏔️ NOVOS ALVOS STAGE 2 / DARVAS BOX BREAKOUT ({len(alertas_stage2)}):\n\n"
        for a in alertas_stage2[:6]:
            bloco_texto += (
                f"🔹 [{a['ticker']}] - {a['nome_empresa']} ({a['setor']})\n"
                f"    - 📊 Contexto Stage 2: Dist. Máx 52W: -{a['dist_52w']}% - Base 20D: {a['amplitude_box']}% - RVOL 5D: {a['rvol_5d']}x\n"
                f"    - ⚙️ Tática: Position Swing (2-6 sem) - Alvo {tp_mult_label} [{regime_macro['modo']}] - BE +1.5R - Trailing SMA20/SMA50 (Sem Time-Stop)\n"
                f"    - 📋 Tipo de Ordem: BUY STOP (Gatilho na quebra do teto da Darvas Box: ${a['gatilho']})\n"
                f"    - 🔢 Risco/Retorno ({tp_mult_label}): Stop Loss: ${a['stop_loss']} - Alvo ({tp_mult_label}): ${a['alvo_tp']}\n"
                f"    - 💰 Dimensionamento: Qtd: {a['qtd_acoes']} - Investimento: ~${a['valor_investir']} USD\n"
                f"    - 📈 Métricas de Força: RS Score: {a['rs_score']}\n"
                f"--------------------------------------------------\n"
            )
        bloco_texto += "\n🔄 LEMBRETE OPERACIONAL: Assim que uma ordem Buy Stop for executada na corretora, altera o estado no Google Sheets para 'ATIVA_M22' para iniciar o rastreio longo pela SMA20/SMA50 sem Time-Stop.\n"
    else:
        bloco_texto += "✅ Nenhum ativo em base longa Stage 2 junto às máximas de 52 semanas hoje.\n"

    enviar_email(bloco_texto)

    with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
        f.write(bloco_texto)

    debug_telegram_ativado = str(configs_dict.get("TELEGRAM_NOTIFICATIONS_DEBUG", "false")).strip().lower() in ["true", "1", "sim", "yes"]
    if debug_telegram_ativado or len(alertas_stage2) > 0 or alerta_gestao_urgente:
        enviar_alerta(
            f"22 🏔️ *MOTOR 22 (STAGE 2 / 52W)*\n\n"
            f"🔍 Execução Concluída ({regime_macro['modo']} - Alvo {tp_mult_label}).\n"
            f"📊 Analisados: *{total_analisados}* - Novos Sinais: *{len(alertas_stage2[:6])}* - Em Gestão: *{qtd_posicoes_auditadas}*\n"
            f"💰 Risco/Trade: *${vol_diaria_usd:.2f}*"
        )


if __name__ == "__main__":
    executar_motor()
