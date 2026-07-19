#Revisão da fase de transformação

"""
2_transformar.py
Fase 2 - Transformação e camada Silver.

Usa o config.py e o banco.py que já estão prontos no projeto.

O que faz:
  1. Lê os dados da Raw.
  2. Converte texto -> DECIMAL (vírgula decimal) e texto -> DATE (DD/MM/AAAA).
  3. Calcula valor_total e duracao_dias em silver_viagem.
  4. Respeita a integridade referencial: só insere pagamento/passagem/trecho
     cujo id_viagem exista em silver_viagem.
  5. É idempotente: faz TRUNCATE nas tabelas Silver antes de recarregar.

Rode depois do 1_extrair.py.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation

from banco import conectar, executar, inserir_em_lote


def para_decimal(valor_texto):
    if valor_texto is None:
        return None
    texto = str(valor_texto).strip()
    if texto == "":
        return None
    texto = texto.replace(".", "").replace(",", ".")  # 1.272,97 -> 1272.97
    try:
        return Decimal(texto)
    except InvalidOperation:
        return None


def para_data(valor_texto):
    if valor_texto is None:
        return None
    texto = str(valor_texto).strip()
    if texto == "":
        return None
    try:
        return datetime.strptime(texto, "%d/%m/%Y").date()
    except ValueError:
        return None


def para_int(valor_texto, default=None):
    if valor_texto is None:
        return default
    texto = str(valor_texto).strip()
    if texto == "":
        return default
    try:
        return int(Decimal(texto.replace(",", ".")))
    except InvalidOperation:
        return default


def inserir_em_blocos(conexao, sql_insert, linhas, tamanho_bloco=5000):
    """Insere em blocos pequenos para não estourar o pacote máximo do MySQL
    (evita o erro 'Lost connection to MySQL server during query')."""
    total = 0
    for i in range(0, len(linhas), tamanho_bloco):
        bloco = linhas[i:i + tamanho_bloco]
        inserir_em_lote(conexao, sql_insert, bloco)
        total += len(bloco)
    return total


def buscar_todos(conexao, sql):
    """SELECT simples que devolve lista de dicts (nome_coluna -> valor)."""
    cursor = conexao.cursor(dictionary=True)
    try:
        cursor.execute(sql)
        return cursor.fetchall()
    finally:
        cursor.close()


# ---------------------------------------------------------------------
# silver_viagem
# ---------------------------------------------------------------------

def transformar_viagem(conexao):
    executar(conexao, "SET FOREIGN_KEY_CHECKS = 0;")
    executar(conexao, "TRUNCATE TABLE silver_viagem;")
    executar(conexao, "SET FOREIGN_KEY_CHECKS = 1;")

    linhas_raw = buscar_todos(conexao, "SELECT * FROM raw_viagem;")

    colunas = [
        "id_viagem", "num_proposta", "situacao", "viagem_urgente",
        "cod_orgao_superior", "nome_orgao_superior", "nome_viajante", "cargo",
        "data_inicio", "data_fim", "destinos", "motivo",
        "valor_diarias", "valor_passagens", "valor_devolucao", "valor_outros_gastos",
        "valor_total", "duracao_dias",
    ]
    placeholders = ", ".join(["%s"] * len(colunas))
    sql_insert = f"INSERT INTO silver_viagem ({', '.join(colunas)}) VALUES ({placeholders})"

    linhas_silver = []
    ignoradas = 0

    for r in linhas_raw:
        id_viagem = (r.get("id_viagem") or "").strip()
        nome_orgao_superior = (r.get("nome_orgao_superior") or "").strip()

        if not id_viagem or not nome_orgao_superior:
            ignoradas += 1
            continue

        data_inicio = para_data(r.get("data_inicio"))
        data_fim = para_data(r.get("data_fim"))

        valor_diarias = para_decimal(r.get("valor_diarias")) or Decimal("0")
        valor_passagens = para_decimal(r.get("valor_passagens")) or Decimal("0")
        valor_devolucao = para_decimal(r.get("valor_devolucao")) or Decimal("0")
        valor_outros_gastos = para_decimal(r.get("valor_outros_gastos")) or Decimal("0")

        valor_total = valor_diarias + valor_passagens + valor_outros_gastos - valor_devolucao

        duracao_dias = None
        if data_inicio and data_fim:
            duracao_dias = (data_fim - data_inicio).days + 1

        linhas_silver.append((
            id_viagem, r.get("num_proposta"), r.get("situacao"), r.get("viagem_urgente"),
            r.get("cod_orgao_superior"), nome_orgao_superior, r.get("nome_viajante"),
            r.get("cargo"), data_inicio, data_fim, r.get("destinos"), r.get("motivo"),
            valor_diarias, valor_passagens, valor_devolucao, valor_outros_gastos,
            valor_total, duracao_dias,
        ))

    inserir_em_blocos(conexao, sql_insert, linhas_silver)
    print(f"[OK] silver_viagem: {len(linhas_silver)} linhas inseridas, {ignoradas} ignoradas.")

    return {row[0] for row in linhas_silver}


# ---------------------------------------------------------------------
# silver_pagamento / silver_passagem / silver_trecho
# ---------------------------------------------------------------------

def transformar_pagamento(conexao, ids_viagem_validos):
    executar(conexao, "TRUNCATE TABLE silver_pagamento;")
    linhas_raw = buscar_todos(conexao, "SELECT * FROM raw_pagamento;")

    colunas = ["id_viagem", "num_proposta", "nome_orgao_pagador", "nome_ug_pagadora",
               "tipo_pagamento", "valor"]
    sql_insert = f"INSERT INTO silver_pagamento ({', '.join(colunas)}) VALUES ({', '.join(['%s']*len(colunas))})"

    linhas_silver = []
    ignoradas = 0

    for r in linhas_raw:
        id_viagem = (r.get("id_viagem") or "").strip()
        tipo_pagamento = (r.get("tipo_pagamento") or "").strip()

        if id_viagem not in ids_viagem_validos or not tipo_pagamento:
            ignoradas += 1
            continue

        valor = para_decimal(r.get("valor"))
        if valor is None or valor < 0:
            ignoradas += 1
            continue

        linhas_silver.append((
            id_viagem, r.get("num_proposta"), r.get("nome_orgao_pagador"),
            r.get("nome_ug_pagadora"), tipo_pagamento, valor,
        ))

    inserir_em_blocos(conexao, sql_insert, linhas_silver)
    print(f"[OK] silver_pagamento: {len(linhas_silver)} linhas inseridas, {ignoradas} ignoradas.")


def transformar_passagem(conexao, ids_viagem_validos):
    executar(conexao, "TRUNCATE TABLE silver_passagem;")
    linhas_raw = buscar_todos(conexao, "SELECT * FROM raw_passagem;")

    colunas = ["id_viagem", "meio_transporte", "pais_origem_ida", "uf_origem_ida",
               "cidade_origem_ida", "pais_destino_ida", "uf_destino_ida",
               "cidade_destino_ida", "valor_passagem", "taxa_servico", "data_emissao"]
    sql_insert = f"INSERT INTO silver_passagem ({', '.join(colunas)}) VALUES ({', '.join(['%s']*len(colunas))})"

    linhas_silver = []
    ignoradas = 0

    for r in linhas_raw:
        id_viagem = (r.get("id_viagem") or "").strip()
        if id_viagem not in ids_viagem_validos:
            ignoradas += 1
            continue

        valor_passagem = para_decimal(r.get("valor_passagem")) or Decimal("0")
        taxa_servico = para_decimal(r.get("taxa_servico")) or Decimal("0")

        linhas_silver.append((
            id_viagem, r.get("meio_transporte"), r.get("pais_origem_ida"),
            r.get("uf_origem_ida"), r.get("cidade_origem_ida"),
            r.get("pais_destino_ida"), r.get("uf_destino_ida"), r.get("cidade_destino_ida"),
            valor_passagem, taxa_servico, para_data(r.get("data_emissao")),
        ))

    inserir_em_blocos(conexao, sql_insert, linhas_silver)
    print(f"[OK] silver_passagem: {len(linhas_silver)} linhas inseridas, {ignoradas} ignoradas.")


def transformar_trecho(conexao, ids_viagem_validos):
    executar(conexao, "TRUNCATE TABLE silver_trecho;")
    linhas_raw = buscar_todos(conexao, "SELECT * FROM raw_trecho;")

    colunas = ["id_viagem", "sequencia_trecho", "origem_data", "origem_uf", "origem_cidade",
               "destino_data", "destino_uf", "destino_cidade", "meio_transporte",
               "numero_diarias"]
    sql_insert = f"INSERT INTO silver_trecho ({', '.join(colunas)}) VALUES ({', '.join(['%s']*len(colunas))})"

    linhas_silver = []
    ignoradas = 0
    vistos = set()

    for r in linhas_raw:
        id_viagem = (r.get("id_viagem") or "").strip()
        if id_viagem not in ids_viagem_validos:
            ignoradas += 1
            continue

        sequencia = para_int(r.get("sequencia_trecho"))
        chave = (id_viagem, sequencia)
        if chave in vistos:
            ignoradas += 1
            continue
        vistos.add(chave)

        numero_diarias = para_decimal(r.get("numero_diarias")) or Decimal("0")

        linhas_silver.append((
            id_viagem, sequencia, para_data(r.get("origem_data")),
            r.get("origem_uf"), r.get("origem_cidade"),
            para_data(r.get("destino_data")), r.get("destino_uf"), r.get("destino_cidade"),
            r.get("meio_transporte"), numero_diarias,
        ))

    inserir_em_blocos(conexao, sql_insert, linhas_silver)
    print(f"[OK] silver_trecho: {len(linhas_silver)} linhas inseridas, {ignoradas} ignoradas.")


def main():
    conexao = conectar()
    try:
        ids_viagem_validos = transformar_viagem(conexao)
        transformar_pagamento(conexao, ids_viagem_validos)
        transformar_passagem(conexao, ids_viagem_validos)
        transformar_trecho(conexao, ids_viagem_validos)
    finally:
        conexao.close()


if __name__ == "__main__":
    main()
