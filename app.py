"""
ETAPA 3 - Aplicacao Flask para consultar a programacao, as sessoes e os ingressos.

Antes de executar:
    python gerar_csv.py
    python criar_banco.py

Executar:
    python app.py        (abre na primeira porta livre a partir de 5000)

Dia da programacao: por padrao abre hoje (ou o dia com sessoes mais proximo). Para
fixar uma data (demonstracoes e testes), defina CINEMA_HOJE com AAAA-MM-DD:
    PowerShell:  $env:CINEMA_HOJE = "2026-12-05"
    CMD:         set CINEMA_HOJE=2026-12-05

Rotas:
    /                      Programacao do dia (?data=AAAA-MM-DD): sessoes por sala
    /filmes                Tabela filmes (filtros: genero, classificacao, titulo)
    /filme/<id_filme>      Ficha do filme e suas sessoes
    /salas                 Tabela salas (o nome leva as sessoes da sala)
    /sessoes               Tabela sessoes (filtros: filme, sala, dia, com lugares livres)
    /sessao/<id_sessao>    Detalhe da sessao com o mapa de assentos
    /clientes              Tabela clientes (filtro: nome/e-mail)
    /cliente/<id_cliente>  Ficha do cliente e seus ingressos
    /ingressos             Tabela ingressos, paginada (filtros: filme, dia, cliente/assento)
"""
import os
import socket
import sqlite3
from datetime import date, datetime, timedelta

from flask import Flask, abort, g, render_template, request
from werkzeug.exceptions import NotFound

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "cinema.db")

# Eixo da programacao do dia: do meio-dia a meia-noite
HORA_INICIO, HORA_FIM = 12, 24
POLTRONAS_POR_FILEIRA = 10
INGRESSOS_POR_PAGINA = 50

CLASSIFICACOES = ["Livre", "10", "12", "14", "16", "18"]
DIAS_SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
               "sexta-feira", "sábado", "domingo"]

# (endpoint, secao do menu, rotulo, tabela no banco)
TABELAS = [
    ("listar_filmes", "filmes", "Filmes", "filmes"),
    ("listar_salas", "salas", "Salas", "salas"),
    ("listar_sessoes", "sessoes", "Sessões", "sessoes"),
    ("listar_clientes", "clientes", "Clientes", "clientes"),
    ("listar_ingressos", "ingressos", "Ingressos", "ingressos"),
]

app = Flask(__name__)


# ---------------------------------------------------------------------------
# Banco de dados: uma conexao por requisicao
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row  # acesso as colunas pelo nome
    return g.db


@app.teardown_appcontext
def fechar_db(_erro=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def consultar(sql, params=(), um=False):
    cursor = get_db().execute(sql, params)
    return cursor.fetchone() if um else cursor.fetchall()


def contar(tabela):
    # 'tabela' vem sempre das constantes do programa, nunca do usuario
    return consultar(f"SELECT COUNT(*) AS n FROM {tabela}", um=True)["n"]


def nao_encontrado(mensagem):
    abort(404, description=mensagem)


def data_valida(texto):
    """Devolve 'AAAA-MM-DD' se o texto for uma data valida; senao, string vazia."""
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


def para_br(iso):
    """'AAAA-MM-DD' -> 'DD/MM/AAAA' (texto vazio se nao houver data); e o formato guardado no banco."""
    return date.fromisoformat(iso).strftime("%d/%m/%Y") if iso else ""


def hoje():
    """Data de referencia da programacao (veja CINEMA_HOJE no topo do arquivo)."""
    fixa = data_valida(os.environ.get("CINEMA_HOJE", "").strip())
    return date.fromisoformat(fixa) if fixa else date.today()


# ---------------------------------------------------------------------------
# Filtros Jinja2
# ---------------------------------------------------------------------------
def para_data(valor):
    """Aceita um date ou um texto 'DD/MM/AAAA' (com ou sem hora) e devolve um date."""
    if isinstance(valor, str):
        return datetime.strptime(valor[:10], "%d/%m/%Y").date()
    return valor


@app.template_filter("reais")
def reais(valor):
    """1234.5 -> R$ 1.234,50"""
    if valor is None:
        return "—"
    texto = f"{abs(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{'-' if valor < 0 else ''}R$ {texto}"


@app.template_filter("data_br")
def data_br(valor):
    """date (ou texto 'DD/MM/AAAA') -> 05/12/2026"""
    if valor is None or valor == "":
        return "—"
    return para_data(valor).strftime("%d/%m/%Y")


@app.template_filter("dia_semana")
def dia_semana(valor):
    return DIAS_SEMANA[para_data(valor).weekday()]


# ---------------------------------------------------------------------------
# Menu lateral (disponivel em todos os templates) e pagina de erro
# ---------------------------------------------------------------------------
@app.context_processor
def injetar_menu():
    return {
        "tabelas": [
            {"endpoint": ep, "secao": secao, "rotulo": rot, "tabela": tabela,
             "total": contar(tabela)}
            for ep, secao, rot, tabela in TABELAS
        ]
    }


@app.errorhandler(404)
def pagina_404(erro):
    mensagem = "Página não encontrada."
    if erro.description != NotFound.description:
        mensagem = erro.description
    return render_template("erro.html", mensagem=mensagem), 404


# ---------------------------------------------------------------------------
# Programacao do dia
# ---------------------------------------------------------------------------
def dia_da_programacao(texto):
    """Interpreta ?data=. Sem data valida: hoje, ou o dia com sessoes mais proximo."""
    if data_valida(texto):
        return date.fromisoformat(texto)

    hoje_iso = hoje().isoformat()
    if consultar("SELECT 1 FROM v_sessao WHERE data_iso = ? LIMIT 1", (hoje_iso,), um=True):
        return hoje()

    proximo = consultar("SELECT MIN(data_iso) AS d FROM v_sessao WHERE data_iso >= ?",
                        (hoje_iso,), um=True)["d"]
    if proximo:
        return date.fromisoformat(proximo)

    ultimo = consultar("SELECT MAX(data_iso) AS d FROM v_sessao", um=True)["d"]
    return date.fromisoformat(ultimo) if ultimo else hoje()


def eixo_do_dia():
    """Posicao (em %) de cada hora cheia sobre o eixo de meio-dia a meia-noite."""
    total = (HORA_FIM - HORA_INICIO) * 60
    return {"horas": [
        {"pos": round((h - HORA_INICIO) * 60 / total * 100, 2), "rotulo": f"{h:02d}h"}
        for h in range(HORA_INICIO, HORA_FIM)
    ]}


def montar_programacao(salas, sessoes):
    """Uma faixa por sala; cada sessao vira um bloco posicionado pelo inicio e pela duracao (em %)."""
    total = (HORA_FIM - HORA_INICIO) * 60
    faixas = {s["id_sala"]: {"id_sala": s["id_sala"], "sala": s["nome"],
                             "capacidade": s["capacidade"], "sessoes": []} for s in salas}
    for linha in sessoes:
        d = dict(linha)
        horas, minutos = map(int, d["hora"].split(":"))
        esq = (horas * 60 + minutos - HORA_INICIO * 60) / total * 100
        esq = min(max(esq, 0), 99)
        d["esq"] = round(esq, 2)
        d["larg"] = round(min(d["duracao_min"] / total * 100, 100 - esq), 2)
        d["esgotada"] = d["vendidos"] >= d["capacidade"]
        faixas[d["id_sala"]]["sessoes"].append(d)
    return list(faixas.values())


@app.route("/")
def index():
    dia = dia_da_programacao(request.args.get("data", "").strip())
    salas = consultar("SELECT id_sala, nome, capacidade FROM salas ORDER BY id_sala")
    sessoes = consultar(
        "SELECT * FROM v_sessao WHERE data = :dia ORDER BY data_hora_iso, id_sala",
        {"dia": dia.strftime("%d/%m/%Y")},
    )
    vendidos = sum(s["vendidos"] for s in sessoes)
    capacidade = sum(s["capacidade"] for s in sessoes)
    totais = {
        "sessoes": len(sessoes), "vendidos": vendidos, "capacidade": capacidade,
        "ocupacao": round(100 * vendidos / capacidade) if capacidade else 0,
        "receita": sum(s["receita"] for s in sessoes),
        "esgotadas": sum(1 for s in sessoes if s["vendidos"] >= s["capacidade"]),
    }
    resumo = [
        {"tabela": tabela, "endpoint": endpoint, "total": contar(tabela),
         "colunas": [c["name"] for c in consultar(f"PRAGMA table_info({tabela})")]}
        for endpoint, _, _, tabela in TABELAS
    ]
    return render_template(
        "index.html", dia=dia,
        anterior=dia - timedelta(days=1), proximo=dia + timedelta(days=1),
        eixo=eixo_do_dia(), programacao=montar_programacao(salas, sessoes),
        sessoes=sessoes, totais=totais, resumo=resumo)


# ---------------------------------------------------------------------------
# Filmes
# ---------------------------------------------------------------------------
@app.route("/filmes")
def listar_filmes():
    filtro = {
        "genero": request.args.get("genero", "").strip(),
        "classificacao": request.args.get("classificacao", "").strip(),
        "q": request.args.get("q", "").strip(),
    }
    if filtro["classificacao"] not in CLASSIFICACOES:
        filtro["classificacao"] = ""
    filmes = consultar(
        """
        SELECT f.id_filme, f.titulo, f.duracao_min, f.genero, f.classificacao,
               (SELECT COUNT(*) FROM sessoes s WHERE s.id_filme = f.id_filme) AS sessoes,
               (SELECT COUNT(*) FROM ingressos i JOIN sessoes s ON s.id_sessao = i.id_sessao
                 WHERE s.id_filme = f.id_filme) AS ingressos
        FROM filmes f
        WHERE (:genero = '' OR f.genero = :genero)
          AND (:classificacao = '' OR f.classificacao = :classificacao)
          AND (:q = '' OR f.titulo LIKE '%' || :q || '%')
        ORDER BY f.titulo
        """,
        filtro,
    )
    generos = consultar("SELECT DISTINCT genero FROM filmes ORDER BY genero")
    return render_template("filmes.html", filmes=filmes, generos=generos,
                           classificacoes=CLASSIFICACOES, filtro=filtro, total=contar("filmes"))


@app.route("/filme/<int:id_filme>")
def detalhe_filme(id_filme):
    filme = consultar("SELECT * FROM filmes WHERE id_filme = ?", (id_filme,), um=True)
    if filme is None:
        nao_encontrado(f"O filme {id_filme} não existe.")
    sessoes = consultar("SELECT * FROM v_sessao WHERE id_filme = ? ORDER BY data_hora_iso, id_sala",
                        (id_filme,))
    return render_template("filme_detalhe.html", filme=filme, sessoes=sessoes,
                           vendidos=sum(s["vendidos"] for s in sessoes),
                           receita=sum(s["receita"] for s in sessoes))


# ---------------------------------------------------------------------------
# Salas
# ---------------------------------------------------------------------------
@app.route("/salas")
def listar_salas():
    salas = consultar(
        """
        SELECT sa.id_sala, sa.nome, sa.capacidade,
               sa.capacidade / :por_fileira AS fileiras,
               (SELECT COUNT(*) FROM sessoes s WHERE s.id_sala = sa.id_sala) AS sessoes,
               (SELECT COUNT(*) FROM ingressos i JOIN sessoes s ON s.id_sessao = i.id_sessao
                 WHERE s.id_sala = sa.id_sala) AS ingressos
        FROM salas sa ORDER BY sa.id_sala
        """,
        {"por_fileira": POLTRONAS_POR_FILEIRA},
    )
    return render_template("salas.html", salas=salas)


# ---------------------------------------------------------------------------
# Sessoes
# ---------------------------------------------------------------------------
@app.route("/sessoes")
def listar_sessoes():
    filtro = {
        "filme": request.args.get("filme", default=0, type=int),
        "sala": request.args.get("sala", default=0, type=int),
        "dia": data_valida(request.args.get("dia", "").strip()),
        "livres": 1 if request.args.get("livres") == "1" else 0,
    }
    sessoes = consultar(
        """
        SELECT * FROM v_sessao
        WHERE (:filme = 0 OR id_filme = :filme)
          AND (:sala = 0 OR id_sala = :sala)
          AND (:dia_br = '' OR data = :dia_br)
          AND (:livres = 0 OR vendidos < capacidade)
        ORDER BY data_hora_iso, id_sala
        """,
        {**filtro, "dia_br": para_br(filtro["dia"])},
    )
    filmes = consultar("SELECT id_filme, titulo FROM filmes ORDER BY titulo")
    salas = consultar("SELECT id_sala, nome FROM salas ORDER BY id_sala")
    return render_template("sessoes.html", sessoes=sessoes, filmes=filmes, salas=salas,
                           filtro=filtro, total=contar("sessoes"))


def montar_mapa(capacidade, ingressos):
    """Fileiras e poltronas da sala; cada poltrona leva o ingresso vendido (ou None, se livre)."""
    vendidos = {i["assento"]: dict(i) for i in ingressos}
    fileiras = []
    for f in range(capacidade // POLTRONAS_POR_FILEIRA):
        letra = chr(65 + f)
        fileiras.append({"letra": letra, "poltronas": [
            {"assento": f"{letra}{n:02d}", "numero": n, "ingresso": vendidos.get(f"{letra}{n:02d}")}
            for n in range(1, POLTRONAS_POR_FILEIRA + 1)
        ]})
    return fileiras


@app.route("/sessao/<int:id_sessao>")
def detalhe_sessao(id_sessao):
    sessao = consultar("SELECT * FROM v_sessao WHERE id_sessao = ?", (id_sessao,), um=True)
    if sessao is None:
        nao_encontrado(f"A sessão {id_sessao} não existe.")
    ingressos = consultar(
        """
        SELECT i.id_ingresso, i.assento, i.id_cliente, c.nome AS cliente
        FROM ingressos i JOIN clientes c ON c.id_cliente = i.id_cliente
        WHERE i.id_sessao = ? ORDER BY i.assento
        """,
        (id_sessao,))
    return render_template("sessao_detalhe.html", s=sessao, ingressos=ingressos,
                           mapa=montar_mapa(sessao["capacidade"], ingressos))


# ---------------------------------------------------------------------------
# Clientes
# ---------------------------------------------------------------------------
@app.route("/clientes")
def listar_clientes():
    filtro = {"q": request.args.get("q", "").strip()}
    clientes = consultar(
        """
        SELECT c.id_cliente, c.nome, c.email,
               (SELECT COUNT(*) FROM ingressos i WHERE i.id_cliente = c.id_cliente) AS ingressos,
               (SELECT COALESCE(SUM(s.preco), 0)
                  FROM ingressos i JOIN sessoes s ON s.id_sessao = i.id_sessao
                 WHERE i.id_cliente = c.id_cliente) AS gasto
        FROM clientes c
        WHERE (:q = '' OR c.nome LIKE '%' || :q || '%' OR c.email LIKE '%' || :q || '%')
        ORDER BY c.nome
        """,
        filtro,
    )
    return render_template("clientes.html", clientes=clientes, filtro=filtro,
                           total=contar("clientes"))


@app.route("/cliente/<int:id_cliente>")
def detalhe_cliente(id_cliente):
    cliente = consultar("SELECT * FROM clientes WHERE id_cliente = ?", (id_cliente,), um=True)
    if cliente is None:
        nao_encontrado(f"O cliente {id_cliente} não existe.")
    ingressos = consultar(
        "SELECT * FROM v_ingresso WHERE id_cliente = ? ORDER BY data_hora_iso, assento", (id_cliente,))
    return render_template("cliente_detalhe.html", cliente=cliente, ingressos=ingressos,
                           gasto=sum(i["preco"] for i in ingressos))


# ---------------------------------------------------------------------------
# Ingressos (paginado: sao muitos)
# ---------------------------------------------------------------------------
ONDE_INGRESSOS = """(:filme = 0 OR id_filme = :filme)
                    AND (:dia_br = '' OR data = :dia_br)
                    AND (:q = '' OR cliente LIKE '%' || :q || '%' OR assento LIKE '%' || :q || '%')"""


@app.route("/ingressos")
def listar_ingressos():
    filtro = {
        "filme": request.args.get("filme", default=0, type=int),
        "dia": data_valida(request.args.get("dia", "").strip()),
        "q": request.args.get("q", "").strip(),
    }
    parametros = {**filtro, "dia_br": para_br(filtro["dia"])}
    quantidade = consultar(f"SELECT COUNT(*) AS n FROM v_ingresso WHERE {ONDE_INGRESSOS}",
                           parametros, um=True)["n"]
    paginas = max(-(-quantidade // INGRESSOS_POR_PAGINA), 1)
    pagina = min(max(request.args.get("pagina", default=1, type=int), 1), paginas)
    ingressos = consultar(
        f"""
        SELECT * FROM v_ingresso WHERE {ONDE_INGRESSOS}
        ORDER BY id_ingresso LIMIT :limite OFFSET :deslocamento
        """,
        {**parametros, "limite": INGRESSOS_POR_PAGINA, "deslocamento": (pagina - 1) * INGRESSOS_POR_PAGINA},
    )
    filmes = consultar("SELECT id_filme, titulo FROM filmes ORDER BY titulo")
    return render_template("ingressos.html", ingressos=ingressos, filmes=filmes, filtro=filtro,
                           pagina=pagina, paginas=paginas, quantidade=quantidade,
                           por_pagina=INGRESSOS_POR_PAGINA, total=contar("ingressos"))


# ---------------------------------------------------------------------------
# Execucao local (em hospedagem, o servidor WSGI importa 'app' diretamente)
# ---------------------------------------------------------------------------
def porta_livre(host, porta):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, porta)) != 0


def escolher_porta(host="127.0.0.1", porta_inicial=5000):
    porta = porta_inicial
    while not porta_livre(host, porta):
        porta += 1
    return porta


if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        raise SystemExit("Banco cinema.db não encontrado. Rode antes: python gerar_csv.py e python criar_banco.py")
    porta = escolher_porta()
    print(f"Servidor em http://127.0.0.1:{porta}")
    app.run(debug=True, port=porta, use_reloader=False)
