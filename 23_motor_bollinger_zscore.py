# ===================================================================================
# SISTEMA DE TRADING INSTITUCIONAL - MOTOR 23: BOLLINGER + Z-SCORE MEAN REVERSION
# ===================================================================================
# Estratégia: Reversão à Média Estatística (Range / Mercado Defensivo ou Baixista)
# Gatilho: Fecho anterior abaixo da BB Inferior (20, 2) + Z-Score <= -2.0 + RSI(14) <= 35
#          seguido de fecho atual DE VOLTA DENTRO da Banda Inferior.
# Alvo: Banda Central (SMA 20) ou 1.5R | Time-Stop: 5 dias úteis (120h)
# Estado no Google Sheets: ATIVA_M23
# ===================================================================================

import os
import sys
import time
import random
import smtplib
import requests
import numpy as np
import pandas as pd
import yfinance as yf
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from zoneinfo import ZoneInfo
import warnings
warnings.filterwarnings("ignore")

from F01_notificador_telegram import enviar_alerta

# Sessão com User-Agent para resiliência no GitHub Actions
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
})

WEBHOOK_URL = os.environ.get("WEBHOOK_URL")
EMAIL_USER = os.environ.get("EMAIL_USER")
EMAIL_PASS = os.environ.get("EMAIL_PASS")

if EMAIL_USER:
    EMAIL_USER = EMAIL_USER.strip()
if EMAIL_PASS:
    EMAIL_PASS = EMAIL_PASS.strip()

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587

RISCO_BASE_USD = 15.50
FICHEIRO_SAIDA = "comboio_bollinger_temp.txt"

# Watchlist de fallback caso o Sheets não devolva lista de ativos
WATCHLIST_PADRAO = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "JPM", "V", "MA", "PG",
    "JNJ", "LLY", "ABBV", "UNH", "HD", "COST", "WMT", "KO", "PEP", "CLX",
    "HAS", "DLTR", "MRK", "XOM", "CVX", "TRV", "CB", "MMC", "ACN", "IBM",
    "PTC", "ADBE", "CRM", "ORCL", "TXN", "QCOM", "AVGO", "AMD", "INTU", "LIN"
]


def gravar_relatorio(conteudo):
    with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
        f.write(conteudo)


def enviar_email(assunto, corpo_texto):
    """Envia o relatório por email via Gmail SMTP."""
    if not EMAIL_USER or not EMAIL_PASS:
        print("[AVISO] EMAIL_USER ou EMAIL_PASS não definidos. Email não enviado.")
        return False

    max_tentativas = 3
    for tentativa in range(max_tentativas):
        try:
            msg = MIMEMultipart()
            msg["From"] = EMAIL_USER
            msg["To"] = EMAIL_USER
            msg["Subject"] = assunto
            msg.attach(MIMEText(corpo_texto, "plain", "utf-8"))

            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15)
            server.starttls()
            server.login(EMAIL_USER, EMAIL_PASS)
            server.sendmail(EMAIL_USER, EMAIL_USER, msg.as_string())
            server.quit()

            print(f"[SUCESSO] Email '{assunto}' enviado com sucesso na tentativa {tentativa + 1}!")
            return True
        except Exception as e:
            print(f"[ERRO] Falha ao enviar email (tentativa {tentativa + 1} de {max_tentativas}): {e}")
            if tentativa < max_tentativas - 1:
                time.sleep(5)
    return False


def buscar_dados_sheets():
    """Obtém posições ativas (ATIVA_M23), watchlist e configs do Google Sheets."""
    posicoes_m23 = {}
    watchlist = set()
    configs = {}
    if not WEBHOOK_URL:
        return posicoes_m23, sorted(WATCHLIST_PADRAO), configs

    try:
        url_alvo = WEBHOOK_URL if "?" in WEBHOOK_URL else f"{WEBHOOK_URL}?aba=Analise Compra"
        resp = requests.get(url_alvo, timeout=15)
        if resp.status_code == 200:
            dados = resp.json()
            if isinstance(dados, dict):
                configs = dados.get("configs", {})
                posicoes = dados.get("posicoesAtivas", {}) or dados.get("posicoes", {})
                for chave, info in posicoes.items():
                    if not isinstance(info, dict):
                        continue
                    t_norm = chave.strip().upper().replace(".", "-")
                    status = str(info.get("status", "")).strip().upper()
                    if status == "ATIVA_M23":
                        posicoes_m23[t_norm] = info
                    if not status.startswith("ATIVA"):
                        watchlist.add(t_norm)
                for w in dados.get("watchlist", []) or []:
                    if isinstance(w, str) and w.strip():
                        watchlist.add(w.strip().upper().replace(".", "-"))
    except Exception as e:
        print(f"[AVISO] Falha ao ler Google Sheets: {e}")

    lista_final = sorted(watchlist) if len(watchlist) >= 10 else sorted(set(WATCHLIST_PADRAO) | watchlist)
    return posicoes_m23, lista_final, configs


def obter_contexto_macro():
    """Consulta SPY e VIX para definir o fator de risco do Motor 23."""
    spy_preco, spy_sma200, spy_var, vix_val = 0.0, 0.0, 0.0, 18.0
    try:
        df_spy = yf.download("SPY", period="1y", interval="1d", progress=False, session=session, timeout=15)
        if not df_spy.empty and len(df_spy) >= 200:
            if isinstance(df_spy.columns, pd.MultiIndex):
                df_spy.columns = df_spy.columns.droplevel(1)
            c = df_spy["Close"].dropna()
            spy_preco = float(c.iloc[-1])
            spy_sma200 = float(c.rolling(200).mean().iloc[-1])
            spy_var = float(((c.iloc[-1] / c.iloc[-2]) - 1.0) * 100.0)

        df_vix = yf.download("^VIX", period="1mo", interval="1d", progress=False, session=session, timeout=15)
        if not df_vix.empty:
            if isinstance(df_vix.columns, pd.MultiIndex):
                df_vix.columns = df_vix.columns.droplevel(1)
            vix_val = float(df_vix["Close"].dropna().iloc[-1])
    except Exception as e:
        print(f"[AVISO] Erro ao consultar contexto macro SPY/VIX: {e}")

    if spy_var <= -2.0 or vix_val > 32.0:
        fator = 0.0
        modo = f"BLOQUEADO (Crash diário SPY {spy_var:.2f}% ou VIX {vix_val:.2f} > 32)"
    elif spy_preco > 0 and spy_sma200 > 0 and spy_preco < spy_sma200:
        fator = 0.50
        modo = f"DEFENSIVO_RANGE (SPY ${spy_preco:.2f} < SMA200 ${spy_sma200:.2f} | VIX: {vix_val:.2f})"
    else:
        fator = 1.00
        modo = f"EXPANSÃO (SPY ${spy_preco:.2f} >= SMA200 ${spy_sma200:.2f} | VIX: {vix_val:.2f})"

    return spy_preco, spy_sma200, spy_var, vix_val, fator, modo


def calcular_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calcular_atr(df, period=14):
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift()).abs()
    low_close = (df["Low"] - df["Close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def descarregar_historico(ticker):
    for _ in range(2):
        try:
            time.sleep(random.uniform(0.15, 0.35))
            df = yf.download(ticker, period="1y", interval="1d", progress=False, session=session, timeout=15)
            if not df.empty and len(df) >= 205:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.droplevel(1)
                return df.dropna()
        except Exception:
            time.sleep(0.8)
    return pd.DataFrame()


def main():
    agora_dt = datetime.now(ZoneInfo("Europe/Lisbon"))
    agora = agora_dt.strftime("%d/%m/%Y %H:%M")
    data_hoje = agora_dt.strftime("%d/%m/%Y")
    print(f"A iniciar Motor 23: Bollinger + Z-Score Mean Reversion ({agora})...")

    posicoes_m23, watchlist, configs = buscar_dados_sheets()
    spy_preco, spy_sma200, spy_var, vix_val, fator, modo_macro = obter_contexto_macro()
    risco_trade = round(RISCO_BASE_USD * fator, 2)

    linhas = [
        f"⚡ RELATÓRIO DETALHADO - MOTOR 23: BOLLINGER + Z-SCORE ({agora})",
        "=" * 68,
        f"🌐 Filtro Macro: {modo_macro} | Lote: {int(fator*100)}%",
        f"💰 Risco Configurado por Trade: ${risco_trade:.2f} USD (Base: ${RISCO_BASE_USD:.2f} | Fator: {int(fator*100)}%)",
        ""
    ]

    # 1. GESTÃO DE POSIÇÕES ATIVAS (ATIVA_M23)
    linhas.append("📌 GESTÃO DE POSIÇÕES ATIVAS:")
    if not posicoes_m23:
        linhas.append("Nenhuma posição ativa detetada para este motor.")
    else:
        for ticker, info in sorted(posicoes_m23.items()):
            qtd = float(info.get("qtd", 0) or 0)
            entrada = float(info.get("precoEntrada", 0) or 0)
            stop = float(info.get("stopLoss", 0) or 0)
            alvo = float(info.get("takeProfit", 0) or 0)
            dias = int(info.get("diasUteis", 0) or 0)

            df_p = descarregar_historico(ticker)
            if df_p.empty:
                linhas.append(f"📌 [ATIVA_M23] {ticker} | Qtd: {qtd} | Entrada: ${entrada:.2f} | Sem cotação hoje.")
                continue

            atual = float(df_p["Close"].iloc[-1])
            sma20 = float(df_p["Close"].rolling(20).mean().iloc[-1])
            if alvo <= 0:
                alvo = round(sma20, 2)

            if stop > 0 and atual <= stop:
                acao = "🛑 FECHAR (STOP LOSS ATINGIDO)"
            elif atual >= sma20 or (alvo > 0 and atual >= alvo):
                acao = "🎯 FECHAR POR ALVO (MÉDIA SMA20 ATINGIDA)"
            elif dias >= 5:
                acao = f"⏱️ FECHAR POR TIME-STOP ({dias}d úteis >= 5d)"
            else:
                acao = f"⏳ MANTER POSIÇÃO (Mean Reversion Bollinger | {dias}d úteis)"

            linhas.append(
                f"📌 [ATIVA_M23] {ticker} ({ticker}) | Qtd: {qtd} | Entrada: ${entrada:.2f} | "
                f"Atual: ${atual:.2f} | {acao}. Alvo SMA20: ${sma20:.2f} | Stop: ${stop:.2f}."
            )

    linhas.append("\n" + "-" * 50 + "\n")

    # 2. VARREDURA DE NOVOS SINAIS
    if fator == 0.0:
        linhas.append(f"🛡️ [MODO DEFENSIVO] Novas entradas Bollinger/Z-Score bloqueadas hoje ({modo_macro}).")
        relatorio = "\n".join(linhas) + "\n"
        gravar_relatorio(relatorio)
        print(relatorio)
        enviar_email(f"tradingRelatorioIA - Motor 23 Bollinger + Z-Score ({data_hoje})", relatorio)
        sys.exit(0)

    sinais = []
    for ticker in watchlist:
        if ticker in posicoes_m23:
            continue

        df = descarregar_historico(ticker)
        if df.empty or len(df) < 205:
            continue

        close = df["Close"]
        sma20 = close.rolling(20).mean()
        std20 = close.rolling(20).std()
        bb_inf = sma20 - (2.0 * std20)
        zscore = (close - sma20) / std20.replace(0, np.nan)
        rsi14 = calcular_rsi(close, 14)
        sma200 = close.rolling(200).mean()
        atr14 = calcular_atr(df, 14)

        c_hoje = float(close.iloc[-1])
        c_ontem = float(close.iloc[-2])
        h_hoje = float(df["High"].iloc[-1])
        bb_inf_hoje = float(bb_inf.iloc[-1])
        bb_inf_ontem = float(bb_inf.iloc[-2])
        sma20_hoje = float(sma20.iloc[-1])
        sma200_hoje = float(sma200.iloc[-1])
        z_ontem = float(zscore.iloc[-2])
        rsi_ontem = float(rsi14.iloc[-2])
        atr_hoje = float(atr14.iloc[-1])

        if any(np.isnan([c_hoje, c_ontem, bb_inf_hoje, bb_inf_ontem, sma20_hoje, sma200_hoje, z_ontem, rsi_ontem, atr_hoje])):
            continue

        cond_desvio = (c_ontem < bb_inf_ontem) and (z_ontem <= -2.0) and (rsi_ontem <= 35.0)
        cond_reentrada = (c_hoje >= bb_inf_hoje) and (c_hoje < sma20_hoje)
        cond_tendencia = c_hoje > sma200_hoje

        if not (cond_desvio and cond_reentrada and cond_tendencia):
            continue

        gatilho = round(h_hoje, 2)
        min_3d = float(df["Low"].iloc[-3:].min())
        stop = round(max(min_3d - (0.5 * atr_hoje), gatilho * 0.90), 2)
        risco_por_acao = gatilho - stop
        if risco_por_acao <= 0:
            continue

        tp_sma20 = round(sma20_hoje, 2)
        tp_15r = round(gatilho + (1.5 * risco_por_acao), 2)
        alvo_tp = min(tp_sma20, tp_15r) if tp_sma20 > gatilho else tp_15r

        qtd = round(risco_trade / risco_por_acao, 2)
        valor_investir = round(qtd * gatilho, 2)
        rr = round((alvo_tp - gatilho) / risco_por_acao, 2)

        if rr < 0.8:
            continue

        sinais.append({
            "ticker": ticker,
            "gatilho": gatilho,
            "stop": stop,
            "tp": alvo_tp,
            "qtd": qtd,
            "valor": valor_investir,
            "z_ontem": round(z_ontem, 2),
            "rsi_ontem": round(rsi_ontem, 1),
            "sma20": round(sma20_hoje, 2),
            "rr": rr
        })

    sinais.sort(key=lambda x: x["z_ontem"])

    if not sinais:
        linhas.append("✅ Nenhum ativo em reentrada estatística de Bollinger/Z-Score hoje. (Modo Silêncio ativo).")
    else:
        linhas.append(f"🎯 NOVOS SINAIS DE REVERSÃO BOLLINGER + Z-SCORE ({len(sinais)}):\n")
        for s in sinais:
            linhas.append(f"🔹 [{s['ticker']}] - {s['ticker']} (Mean Reversion)")
            linhas.append(
                f"- 📊 Contexto Técnico: Reentrada BB Inferior (20,2) | Z-Score(ontem): {s['z_ontem']} | "
                f"RSI(14): {s['rsi_ontem']} | SMA20: ${s['sma20']:.2f} (> SMA200)"
            )
            linhas.append(f"- ⚙️ Tática: Reversão à Média Estatística (Alvo SMA20 / {s['rr']}R | Time-Stop 120h / 5d úteis)")
            linhas.append(f"- 📋 Tipo de Ordem: BUY STOP (Gatilho na quebra da máxima de hoje: ${s['gatilho']:.2f})")
            linhas.append(f"- 🔢 Dados Exatos: Gatilho Compra: ${s['gatilho']:.2f} | Stop Loss: ${s['stop']:.2f} | Alvo TP: ${s['tp']:.2f}")
            linhas.append(f"- 💰 Dimensionamento: Qtd: {s['qtd']} | Valor a Investir: ~${s['valor']:.2f} USD")
            linhas.append("-" * 50)

    relatorio = "\n".join(linhas) + "\n"
    gravar_relatorio(relatorio)
    print(relatorio)

    # Envio do relatório por email
    enviar_email(f"tradingRelatorioIA - Motor 23 Bollinger + Z-Score ({data_hoje})", relatorio)

    debug_tg = str(configs.get("TELEGRAM_NOTIFICATIONS_DEBUG", "false")).strip().lower() in ["true", "1", "sim", "yes"]

    if sinais:
        msg_tg = (
            f"23 📊 *MOTOR BOLLINGER + Z-SCORE*\n\n"
            f"🔍 {len(sinais)} sinal(is) de reversão detetado(s): {', '.join(s['ticker'] for s in sinais[:6])}\n"
            f"Regime: {modo_macro}"
        )
        enviar_alerta(msg_tg)
    elif debug_tg:
        msg_tg = (
            f"23 📊 *MOTOR BOLLINGER + Z-SCORE*\n\n"
            f"✅ 0 sinais de reversão hoje (Modo Silêncio).\n"
            f"Regime: {modo_macro}"
        )
        enviar_alerta(msg_tg)


if __name__ == "__main__":
    main()
