# carteira-dividendos

Coleta automática, todo dia útil, de cotações e proventos (dividendos e JCP) de ações da B3,
usando a API [brapi.dev](https://brapi.dev) para as cotações e as páginas públicas da B3 para os proventos. O resultado é publicado como um arquivo JSON neste
repositório público, para ser lido por outro agente que faz um resumo diário da carteira.

> Este repositório é **público**. Ele contém só a lista de tickers acompanhados — nunca coloque
> aqui quantidades de ações, valores investidos ou o seu token.

## Onde estão os dados

- `data/cotacoes.json`: sempre a coleta mais recente.
  Link direto (raw): `https://raw.githubusercontent.com/<seu-usuario>/carteira-dividendos/main/data/cotacoes.json`
- `data/historico/AAAA-MM-DD.json`: uma cópia por dia, para histórico.

## O que cada arquivo faz

| Arquivo | Função |
|---|---|
| `config/tickers.json` | Lista de tickers: `carteira` (suas ações) e `estudo` (ações que você quer acompanhar). |
| `src/coletar.py` | O programa: busca as cotações na brapi (um ticker por vez) e os proventos na B3, e grava os JSONs em `data/`. |
| `requirements.txt` | Bibliotecas Python que o programa usa (`requests`, `python-dotenv`, `tzdata`). |
| `.github/workflows/coletar.yml` | "Receita" do GitHub Actions: roda o programa de segunda a sexta às 19:00 (Brasília) e faz commit dos JSONs. |
| `.env.example` | Modelo do arquivo `.env`, onde fica o seu token quando você roda no seu computador. |
| `.gitignore` | Lista de arquivos que o Git deve ignorar (inclui o `.env`, para o token nunca ser publicado). |

## Formato do JSON

```json
{
  "atualizado_em": "2026-11-26T18:05:12-03:00",
  "fonte": "brapi.dev",
  "carteira": {
    "TAEE4": {
      "nome": "...",
      "preco": 12.34,
      "variacao_dia_pct": 0.5,
      "variacao_dia_rs": 0.06,
      "fechamento_anterior": 12.28,
      "data_hora_cotacao": "2026-11-26T17:59:00-03:00",
      "maxima_52s": 13.0,
      "minima_52s": 10.5,
      "dividend_yield_12m_pct": 9.1,
      "proventos_12m_por_acao": 1.11,
      "proventos_anunciados": [
        { "tipo": "DIVIDENDO", "valor_por_acao": 0.3, "data_com": "2026-12-01",
          "data_pagamento": "2026-12-20", "data_aprovacao": "2026-11-10", "referente_a": "3º Trimestre/2026" }
      ],
      "proventos_recentes": [],
      "avisos": []
    }
  },
  "estudo": { "...": {} },
  "avisos": ["lista de problemas encontrados na coleta"]
}
```

- **data_com**: último dia para comprar a ação e ter direito ao provento (`lastDatePrior` na brapi).
- **proventos_anunciados**: ainda não pagos, ou com data com de hoje em diante.
- **proventos_recentes**: já pagos, com data com nos últimos 12 meses.
- **dividend_yield_12m_pct**: soma dos proventos com data com nos últimos 12 meses ÷ preço atual (calculado pelo script).
- **Por que os proventos vêm da B3?** No plano gratuito da brapi, dividendos e dividend yield exigem o plano pago Startup. A B3 publica esses dados de graça, sem token.
- A B3 só lista os proventos mais recentes de cada empresa. Por isso, o DY de empresas com poucos anúncios recentes pode sair menor do que o real.
- Se algum dado não vier (ex.: recurso que exige plano pago), o campo fica `null` e o motivo aparece em `avisos`.

## Como rodar no seu computador

1. Instale o [Python 3.12+](https://www.python.org/downloads/).
2. Abra o PowerShell na pasta do projeto e instale as dependências:
   ```powershell
   python -m pip install -r requirements.txt
   ```
3. Copie o modelo do arquivo de token:
   ```powershell
   Copy-Item .env.example .env
   ```
4. Abra o `.env` num editor (ex.: `notepad .env`) e cole o seu token depois do `=`:
   `BRAPI_TOKEN=seu_token_aqui`
5. Rode:
   ```powershell
   python src/coletar.py
   ```
   O resultado aparece em `data/cotacoes.json`.

## Como adicionar ou remover tickers

Edite `config/tickers.json`. Cada lista é uma sequência de códigos entre aspas, separados por vírgula:

```json
{
  "carteira": ["BBAS3", "TAEE4", "NOVO3"],
  "estudo": ["ITUB4", "VIVT3"]
}
```

Depois faça commit e push da mudança (ou edite direto no site do GitHub, clicando no arquivo e no ícone de lápis).
A próxima coleta já usa a lista nova.

**Limite do plano gratuito**: cada ticker usa 1 requisição da brapi por dia (a cotação; os proventos vêm da B3).
Com 17 tickers são ~17 por dia útil, ~380 por mês — bem abaixo das 15.000 mensais do plano gratuito.

## Como o token fica guardado no GitHub

O workflow lê o token de um *secret* chamado `BRAPI_TOKEN`
(Settings > Secrets and variables > Actions > New repository secret). Secrets não ficam visíveis
no código nem nos logs.

## Observações

- O workflow também roda em feriados da B3 (de segunda a sexta); nesses dias os preços simplesmente repetem o último fechamento.
- Para rodar manualmente: aba **Actions** > **Coletar cotações** > **Run workflow**.
