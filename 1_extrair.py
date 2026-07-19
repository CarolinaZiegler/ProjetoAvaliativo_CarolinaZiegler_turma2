#Revisão da fase de extração

"""
1_extrair.py
Fase 1 - Extração e camada Raw.

Usa o config.py e o banco.py que já estão prontos no projeto.

O que faz:
  1. Se os 4 CSVs não estiverem em PASTA_DADOS, baixa o .zip do Google Drive
     (usando DRIVE_FILE_ID do config.py) e extrai.
  2. Lê cada CSV em blocos de TAMANHO_BLOCO linhas.
  3. Carrega cada bloco na tabela Raw correspondente, sem alterar o conteúdo.
  4. É idempotente: faz TRUNCATE na tabela antes de carregar (então pode
     rodar várias vezes sem duplicar).
  5. É resiliente: cada arquivo roda dentro de um try/except, então um
     erro em um CSV não impede o processamento dos outros.

Rode depois de já ter executado o 0_criar_banco.sql no MySQL.
"""

import csv
import re
import unicodedata
import zipfile

import gdown

import config
from banco import conectar, executar, inserir_em_lote


# =====================================================================
# Mapeamento: cabeçalho normalizado do CSV -> coluna da tabela Raw
# (o cabeçalho do CSV é normalizado: sem acento, minúsculo, "_" no lugar
# de espaço, antes de comparar com estas chaves)
# =====================================================================

MAPA_VIAGEM = {
    "identificador_do_processo_de_viagem": "id_viagem",
    "numero_da_proposta_pcdp": "num_proposta",
    "situacao": "situacao",
    "viagem_urgente": "viagem_urgente",
    "codigo_do_orgao_superior": "cod_orgao_superior",
    "nome_do_orgao_superior": "nome_orgao_superior",
    "codigo_orgao_solicitante": "cod_orgao_solicitante",
    "nome_orgao_solicitante": "nome_orgao_solicitante",
    "cpf_viajante": "cpf_viajante",
    "nome": "nome_viajante",
    "cargo": "cargo",
    "periodo_data_de_inicio": "data_inicio",
    "periodo_data_de_fim": "data_fim",
    "destinos": "destinos",
    "motivo": "motivo",
    "valor_diarias": "valor_diarias",
    "valor_passagens": "valor_passagens",
    "valor_devolucao": "valor_devolucao",
    "valor_outros_gastos": "valor_outros_gastos",
}

MAPA_PAGAMENTO = {
    "identificador_do_processo_de_viagem": "id_viagem",
    "numero_da_proposta_pcdp": "num_proposta",
    "codigo_do_orgao_superior": "cod_orgao_superior",
    "nome_do_orgao_superior": "nome_orgao_superior",
    "codigo_do_orgao_pagador": "cod_orgao_pagador",
    "nome_do_orgao_pagador": "nome_orgao_pagador",
    "codigo_da_unidade_gestora_pagadora": "cod_ug_pagadora",
    "nome_da_unidade_gestora_pagadora": "nome_ug_pagadora",
    "tipo_de_pagamento": "tipo_pagamento",
    "valor": "valor",
}

MAPA_PASSAGEM = {
    "identificador_do_processo_de_viagem": "id_viagem",
    "meio_de_transporte": "meio_transporte",
    "pais_origem_ida": "pais_origem_ida",
    "uf_origem_ida": "uf_origem_ida",
    "cidade_origem_ida": "cidade_origem_ida",
    "pais_destino_ida": "pais_destino_ida",
    "uf_destino_ida": "uf_destino_ida",
    "cidade_destino_ida": "cidade_destino_ida",
    "pais_origem_volta": "pais_origem_volta",
    "uf_origem_volta": "uf_origem_volta",
    "cidade_origem_volta": "cidade_origem_volta",
    "pais_destino_volta": "pais_destino_volta",
    "uf_destino_volta": "uf_destino_volta",
    "cidade_destino_volta": "cidade_destino_volta",
    "valor_da_passagem": "valor_passagem",
    "taxa_de_servico": "taxa_servico",
    "data_da_emissao_compra": "data_emissao",
}

MAPA_TRECHO = {
    "identificador_do_processo_de_viagem": "id_viagem",
    "sequencia_trecho": "sequencia_trecho",
    "origem_data": "origem_data",
    "origem_pais": "origem_pais",
    "origem_uf": "origem_uf",
    "origem_cidade": "origem_cidade",
    "destino_data": "destino_data",
    "destino_pais": "destino_pais",
    "destino_uf": "destino_uf",
    "destino_cidade": "destino_cidade",
    "meio_de_transporte": "meio_transporte",
    "numero_diarias": "numero_diarias",
    "missao": "missao",
}

MAPAS = {
    "viagem": MAPA_VIAGEM,
    "pagamento": MAPA_PAGAMENTO,
    "passagem": MAPA_PASSAGEM,
    "trecho": MAPA_TRECHO,
}


def normalizar_cabecalho(texto):
    texto = texto.strip()
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = texto.lower()
    texto = re.sub(r"[^a-z0-9]+", "_", texto).strip("_")
    return texto


def garantir_csvs_disponiveis():
    """Se os 4 CSVs já existem em PASTA_DADOS, não faz nada. Senão, baixa e extrai o zip."""
    config.PASTA_DADOS.mkdir(parents=True, exist_ok=True)

    faltando = [
        info["csv"] for info in config.ARQUIVOS.values()
        if not (config.PASTA_DADOS / info["csv"]).exists()
    ]

    if not faltando:
        print("Todos os CSVs já estão em data/, pulando download.")
        return

    print(f"Faltando: {faltando}. Baixando .zip do Google Drive...")
    zip_path = config.PASTA_DADOS / "viagens.zip"
    url = f"https://drive.google.com/uc?id={config.DRIVE_FILE_ID}"
    gdown.download(url, str(zip_path), quiet=False)

    with zipfile.ZipFile(zip_path, "r") as z:
        z.extractall(config.PASTA_DADOS)

    print("Extração concluída.")


def carregar_csv_na_raw(conexao, nome_csv, tabela_raw, mapa_colunas):
    caminho = config.PASTA_DADOS / nome_csv

    try:
        if not caminho.exists():
            raise FileNotFoundError(f"Arquivo não encontrado: {caminho}")

        # idempotência: zera a tabela antes de recarregar
        executar(conexao, f"TRUNCATE TABLE {tabela_raw};")

        with open(caminho, encoding=config.CSV_ENCODING, newline="") as f:
            leitor = csv.reader(f, delimiter=config.CSV_SEPARADOR)
            cabecalho_original = next(leitor)
            cabecalho_normalizado = [normalizar_cabecalho(c) for c in cabecalho_original]

            colunas_destino = []
            indices_validos = []
            for i, col in enumerate(cabecalho_normalizado):
                if col in mapa_colunas:
                    colunas_destino.append(mapa_colunas[col])
                    indices_validos.append(i)

            if not colunas_destino:
                raise ValueError(
                    f"Nenhuma coluna do cabeçalho de {nome_csv} bateu com o mapeamento. "
                    f"Cabeçalho lido: {cabecalho_original}"
                )

            placeholders = ", ".join(["%s"] * len(colunas_destino))
            colunas_sql = ", ".join(colunas_destino)
            sql_insert = f"INSERT INTO {tabela_raw} ({colunas_sql}) VALUES ({placeholders})"

            total_inserido = 0
            bloco = []
            for linha in leitor:
                valores = [linha[i] if i < len(linha) else None for i in indices_validos]
                bloco.append(tuple(valores))

                if len(bloco) >= config.TAMANHO_BLOCO:
                    inserir_em_lote(conexao, sql_insert, bloco)
                    total_inserido += len(bloco)
                    bloco = []

            if bloco:
                inserir_em_lote(conexao, sql_insert, bloco)
                total_inserido += len(bloco)

        print(f"[OK] {tabela_raw}: {total_inserido} linhas carregadas.")

    except Exception as e:
        print(f"[ERRO] Falha ao carregar {nome_csv} em {tabela_raw}: {e}")


def main():
    garantir_csvs_disponiveis()

    conexao = conectar()
    try:
        for chave, info in config.ARQUIVOS.items():
            carregar_csv_na_raw(conexao, info["csv"], info["tabela_raw"], MAPAS[chave])
    finally:
        conexao.close()


if __name__ == "__main__":
    main()
