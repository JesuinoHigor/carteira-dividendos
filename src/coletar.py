"""
Coleta cotações (brapi.dev) e proventos (B3) de ações e grava em
data/cotacoes.json (sempre a versão mais recente) e data/historico/AAAA-MM-DD.json.

Como rodar:
    python src/coletar.py

O token da brapi é lido da variável de ambiente BRAPI_TOKEN
(localmente, ela pode vir de um arquivo .env na raiz do projeto).

Fontes:
  * brapi.dev  /api/v2/stocks/quote  -> preço, variação, máxima/mínima de 52 semanas.
    O plano gratuito aceita 1 ação por requisição, uma de cada vez; por isso o
    script busca um ticker por vez, com pausa entre as chamadas.
    (Proventos e dividend yield da brapi exigem o plano pago "Startup".)
  * B3 (sistemaswebb3-listados.b3.com.br, páginas públicas de "Empresas listadas")
    -> dividendos e JCP: valor por ação, data com e data de pagamento.
    O dividend yield de 12 meses é calculado a partir desses proventos.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Configurações gerais
# ---------------------------------------------------------------------------
RAIZ = Path(__file__).resolve().parent.parent          # pasta do projeto
ARQ_TICKERS = RAIZ / "config" / "tickers.json"
ARQ_SAIDA = RAIZ / "data" / "cotacoes.json"
PASTA_HISTORICO = RAIZ / "data" / "historico"

BRAPI_URL = "https://brapi.dev/api/v2/stocks"
B3_URL = "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall"

FUSO = ZoneInfo("America/Sao_Paulo")
PAUSA_ENTRE_REQUISICOES = 1.0   # segundos entre chamadas
TIMEOUT = 30                    # segundos para cada requisição
MAX_TENTATIVAS = 3              # tentativas em caso de erro temporário (429/5xx)
DIAS_PROVENTOS_RECENTES = 365   # proventos com data com nos últimos 12 meses


class ErroFonte(Exception):
    """Erro ao consultar uma fonte de dados (brapi ou B3)."""


# ---------------------------------------------------------------------------
# Requisição HTTP genérica, com novas tentativas para erros temporários
# ---------------------------------------------------------------------------
def http_get_json(sessao: requests.Session, url: str, params: dict | None = None,
                  headers: dict | None = None):
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        time.sleep(PAUSA_ENTRE_REQUISICOES)
        try:
            resp = sessao.get(url, params=params, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as e:
            if tentativa == MAX_TENTATIVAS:
                raise ErroFonte(f"falha de conexão: {e}") from e
            time.sleep(2 * tentativa)
            continue

        if resp.status_code in (429, 500, 502, 503, 504) and tentativa < MAX_TENTATIVAS:
            espera = resp.headers.get("Retry-After")
            time.sleep(min(float(espera), 60) if espera and espera.isdigit() else 5 * tentativa)
            continue

        try:
            corpo = resp.json()
        except ValueError:
            raise ErroFonte(f"HTTP {resp.status_code}: resposta não é JSON")
        return resp.status_code, corpo

    raise ErroFonte("número máximo de tentativas atingido")


# ---------------------------------------------------------------------------
# brapi.dev: cotação
# ---------------------------------------------------------------------------
def brapi_cotacao(sessao: requests.Session, token: str, ticker: str) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else None
    status, corpo = http_get_json(sessao, f"{BRAPI_URL}/quote", {"symbols": ticker}, headers)
    if status != 200 or (isinstance(corpo, dict) and corpo.get("error")):
        codigo = corpo.get("code", "") if isinstance(corpo, dict) else ""
        msg = corpo.get("message", "sem mensagem") if isinstance(corpo, dict) else ""
        raise ErroFonte(f"HTTP {status} {codigo}: {msg}")
    resultados = corpo.get("results") or []
    if not resultados or not resultados[0].get("data"):
        raise ErroFonte("a brapi não devolveu dados para este ticker")
    return resultados[0]["data"]


# ---------------------------------------------------------------------------
# B3: proventos
# ---------------------------------------------------------------------------
def b3_chamar(sessao: requests.Session, metodo: str, parametros: dict):
    """As páginas da B3 recebem os parâmetros como JSON codificado em base64 na URL."""
    codificado = base64.b64encode(
        json.dumps(parametros, separators=(",", ":")).encode()).decode()
    status, corpo = http_get_json(sessao, f"{B3_URL}/{metodo}/{codificado}")
    if status != 200:
        raise ErroFonte(f"B3 HTTP {status} em {metodo}")
    return corpo


class ProventosB3:
    """Busca proventos na B3, guardando em memória os dados de cada empresa
    (ex.: TAEE4 e TAEE11 são da mesma empresa, TAEE, e só são buscados uma vez)."""

    def __init__(self, sessao: requests.Session):
        self.sessao = sessao
        self.cache: dict[str, dict] = {}

    def _empresa(self, emissor: str) -> dict:
        if emissor in self.cache:
            return self.cache[emissor]

        # 1) Procura a empresa pelo código de 4 letras para descobrir o código CVM
        busca = b3_chamar(self.sessao, "GetInitialCompanies",
                          {"language": "pt-br", "pageNumber": 1, "pageSize": 20, "company": emissor})
        achadas = [r for r in busca.get("results", []) if r.get("issuingCompany") == emissor]
        if not achadas:
            raise ErroFonte(f"empresa '{emissor}' não encontrada na B3")
        codigo_cvm = achadas[0]["codeCVM"]

        # 2) Detalhes: lista de tickers da empresa com o ISIN de cada um
        detalhe = b3_chamar(self.sessao, "GetDetail", {"codeCVM": codigo_cvm, "language": "pt-br"})
        isins = {c["code"]: c["isin"] for c in detalhe.get("otherCodes") or []}

        # 3) Proventos em dinheiro (dividendos, JCP, rendimentos)
        suplemento = b3_chamar(self.sessao, "GetListedSupplementCompany",
                               {"issuingCompany": emissor, "language": "pt-br"})
        proventos = suplemento[0].get("cashDividends") or [] if suplemento else []

        self.cache[emissor] = {"isins": isins, "proventos": proventos}
        return self.cache[emissor]

    def do_ticker(self, ticker: str) -> list[dict]:
        empresa = self._empresa(ticker[:4])
        isin = empresa["isins"].get(ticker)
        if not isin:
            raise ErroFonte(f"ISIN de {ticker} não encontrado na B3")
        return [p for p in empresa["proventos"] if p.get("isinCode") == isin]


# ---------------------------------------------------------------------------
# Funções auxiliares de formatação
# ---------------------------------------------------------------------------
def data_b3(valor: str | None) -> str | None:
    """Converte '16/11/2026' em '2026-11-16'. Datas vazias ou '31/12/9999' viram None."""
    if not valor:
        return None
    try:
        d = datetime.strptime(valor.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None
    return None if d.year >= 9999 else d.isoformat()


def numero_b3(valor: str | None) -> float | None:
    """Converte '0,35203605232' (vírgula decimal) em 0.35203605232."""
    if valor in (None, ""):
        return None
    try:
        return float(str(valor).replace(".", "").replace(",", "."))
    except ValueError:
        return None


def para_datahora_br(valor: str | None) -> str | None:
    """Converte um horário ISO em UTC para ISO 8601 no fuso de São Paulo."""
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        return dt.astimezone(FUSO).isoformat(timespec="seconds")
    except ValueError:
        return valor


def tipo_provento(label: str | None) -> str:
    """Traduz o rótulo da B3 para um nome simples."""
    rotulo = (label or "").upper()
    if "JCP" in rotulo or "JRS" in rotulo or "JUROS" in rotulo:
        return "JCP"
    if "DIVIDEND" in rotulo:
        return "DIVIDENDO"
    if "REND" in rotulo:
        return "RENDIMENTO"
    return rotulo or "DESCONHECIDO"


# ---------------------------------------------------------------------------
# Coleta de um ticker
# ---------------------------------------------------------------------------
def coletar_ticker(sessao: requests.Session, token: str, b3: ProventosB3,
                   ticker: str, hoje) -> dict:
    """Busca todos os dados de um ticker. Nunca lança exceção: problemas
    viram null + uma mensagem em 'avisos'."""
    dados = {
        "nome": None,
        "preco": None,
        "variacao_dia_pct": None,
        "variacao_dia_rs": None,
        "fechamento_anterior": None,
        "data_hora_cotacao": None,
        "maxima_52s": None,
        "minima_52s": None,
        "dividend_yield_12m_pct": None,
        "proventos_12m_por_acao": None,
        "proventos_anunciados": [],
        "proventos_recentes": [],
        "avisos": [],
    }

    # 1) Cotação (brapi) ---------------------------------------------------
    try:
        q = brapi_cotacao(sessao, token, ticker)
        dados["nome"] = q.get("longName") or q.get("shortName")
        dados["preco"] = q.get("regularMarketPrice")
        dados["variacao_dia_pct"] = q.get("regularMarketChangePercent")
        dados["variacao_dia_rs"] = q.get("regularMarketChange")
        dados["fechamento_anterior"] = q.get("regularMarketPreviousClose")
        dados["data_hora_cotacao"] = para_datahora_br(q.get("regularMarketTime"))
        dados["maxima_52s"] = q.get("fiftyTwoWeekHigh")
        dados["minima_52s"] = q.get("fiftyTwoWeekLow")
        for campo in ("nome", "preco", "variacao_dia_pct", "data_hora_cotacao",
                      "maxima_52s", "minima_52s"):
            if dados[campo] is None:
                dados["avisos"].append(f"cotação: campo '{campo}' não veio na resposta da brapi")
    except ErroFonte as e:
        dados["avisos"].append(f"cotação indisponível (brapi): {e}")

    # 2) Proventos (B3) ----------------------------------------------------
    try:
        brutos = b3.do_ticker(ticker)
        limite = (hoje - timedelta(days=DIAS_PROVENTOS_RECENTES)).isoformat()
        hoje_iso = hoje.isoformat()
        soma_12m = 0.0

        for p in brutos:
            item = {
                "tipo": tipo_provento(p.get("label")),
                "valor_por_acao": numero_b3(p.get("rate")),
                "data_com": data_b3(p.get("lastDatePrior")),
                "data_pagamento": data_b3(p.get("paymentDate")),
                "data_aprovacao": data_b3(p.get("approvedOn")),
                "referente_a": (p.get("relatedTo") or "").strip() or None,
            }
            data_com = item["data_com"] or ""
            data_pag = item["data_pagamento"]

            # "Anunciado" = ainda não pago (ou sem data de pagamento definida),
            # ou com data com de hoje em diante
            if data_pag is None or data_pag > hoje_iso or data_com >= hoje_iso:
                dados["proventos_anunciados"].append(item)
            elif data_com >= limite:
                dados["proventos_recentes"].append(item)

            # Soma para o DY: data com nos últimos 12 meses (até hoje)
            if limite <= data_com <= hoje_iso and item["valor_por_acao"] is not None:
                soma_12m += item["valor_por_acao"]

        dados["proventos_anunciados"].sort(key=lambda x: x["data_com"] or "")
        dados["proventos_recentes"].sort(key=lambda x: x["data_com"] or "", reverse=True)
        dados["proventos_12m_por_acao"] = round(soma_12m, 6)
        if dados["preco"]:
            dados["dividend_yield_12m_pct"] = round(soma_12m / dados["preco"] * 100, 2)
        else:
            dados["avisos"].append("dividend yield não calculado: sem preço")
        if not brutos:
            dados["avisos"].append("a B3 não listou proventos recentes para este ticker")
    except (ErroFonte, KeyError, IndexError, TypeError) as e:
        dados["proventos_anunciados"] = None
        dados["proventos_recentes"] = None
        dados["avisos"].append(f"proventos indisponíveis (B3): {e}")

    return dados


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main() -> int:
    load_dotenv(RAIZ / ".env")   # localmente, lê o token do arquivo .env
    token = os.environ.get("BRAPI_TOKEN", "").strip()

    agora = datetime.now(FUSO)
    saida = {
        "atualizado_em": agora.isoformat(timespec="seconds"),
        "fonte": "brapi.dev",
        "fonte_proventos": "B3 (sistemaswebb3-listados.b3.com.br)",
        "observacoes": {
            "dividend_yield_12m_pct": "Soma dos proventos com data com nos últimos 12 meses dividida pelo preço atual, em %.",
            "data_com": "Último dia para comprar a ação e ter direito ao provento (lastDatePrior).",
            "proventos_anunciados": "Proventos ainda não pagos ou com data com de hoje em diante.",
            "proventos_recentes": "Proventos já pagos com data com nos últimos 12 meses.",
        },
        "carteira": {},
        "estudo": {},
        "avisos": [],
    }

    if not token:
        saida["avisos"].append("BRAPI_TOKEN não definido: usando acesso sem token (só funciona para poucos tickers de teste)")

    with open(ARQ_TICKERS, encoding="utf-8") as f:
        listas = json.load(f)

    sessao = requests.Session()
    sessao.headers["User-Agent"] = "carteira-dividendos/1.0"
    b3 = ProventosB3(sessao)

    for grupo in ("carteira", "estudo"):
        for ticker in listas.get(grupo, []):
            ticker = ticker.strip().upper()
            print(f"[{grupo}] {ticker}...", flush=True)
            dados = coletar_ticker(sessao, token, b3, ticker, agora.date())
            saida[grupo][ticker] = dados
            for aviso in dados["avisos"]:
                saida["avisos"].append(f"{ticker}: {aviso}")

    # Grava os arquivos de saída
    ARQ_SAIDA.parent.mkdir(parents=True, exist_ok=True)
    PASTA_HISTORICO.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(saida, ensure_ascii=False, indent=2)
    ARQ_SAIDA.write_text(texto + "\n", encoding="utf-8")
    (PASTA_HISTORICO / f"{agora.date().isoformat()}.json").write_text(texto + "\n", encoding="utf-8")

    total = len(saida["carteira"]) + len(saida["estudo"])
    sem_preco = [t for g in ("carteira", "estudo") for t, d in saida[g].items() if d["preco"] is None]
    print(f"Pronto: {total} tickers, {len(saida['avisos'])} avisos. Arquivo: {ARQ_SAIDA}")

    # Só falha (código de saída 1) se NENHUM ticker trouxe preço — aí algo grave aconteceu
    if total and len(sem_preco) == total:
        print("ERRO: nenhum ticker retornou cotação. Verifique o token.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
