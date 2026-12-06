"""Calcula métricas dos grafos e cruzamentos a partir da coleta local."""
import csv
import json
import re
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx

BASE = Path(__file__).resolve().parents[1]
SAIDA = BASE / "Artigo" / "Fontes" / "figuras"
SAIDA.mkdir(parents=True, exist_ok=True)


def ler_csv(nome):
    with (BASE / "Resultados" / "Tabelas" / nome).open(encoding="utf-8-sig", newline="") as arquivo:
        return list(csv.DictReader(arquivo, delimiter=";"))


def resumir(grafo):
    componentes = sorted(nx.connected_components(grafo), key=len, reverse=True)
    maior = grafo.subgraph(componentes[0])
    distancias = Counter(
        distancia
        for origem, alcancaveis in nx.all_pairs_shortest_path_length(maior)
        for destino, distancia in alcancaveis.items()
        if origem < destino
    )
    centralidade = nx.betweenness_centrality(grafo)
    comunidades = nx.community.greedy_modularity_communities(grafo, weight="peso")
    return {
        "nos": len(grafo),
        "arestas": grafo.number_of_edges(),
        "graus": dict(sorted(Counter(dict(grafo.degree()).values()).items())),
        "grau_medio": 2 * grafo.number_of_edges() / len(grafo),
        "componentes": dict(sorted(Counter(map(len, componentes)).items())),
        "maior_componente": len(maior),
        "clusterizacao_media": nx.average_clustering(grafo),
        "transitividade": nx.transitivity(grafo),
        "distancias_maior_componente": dict(sorted(distancias.items())),
        "distancia_media": nx.average_shortest_path_length(maior),
        "diametro": nx.diameter(maior),
        "betweenness": sorted(centralidade.items(), key=lambda item: (-item[1], item[0]))[:5],
        "assortatividade": nx.degree_assortativity_coefficient(grafo),
        "modularidade_ponderada": nx.community.modularity(grafo, comunidades, weight="peso"),
        "tamanhos_comunidades": dict(sorted(Counter(map(len, comunidades)).items())),
    }


lives = ler_csv("lives.csv")
kick = [linha for linha in lives if linha["plataforma"] == "kick"]
grafo_canais = nx.Graph()
grafo_lives = nx.Graph()
grafo_canais.add_nodes_from(sorted({linha["canal"] for linha in kick}))
grafo_lives.add_nodes_from((linha["canal"], linha["live"]) for linha in kick)
for linha in ler_csv("arestas_canais.csv"):
    if linha["plataforma"] == "kick":
        grafo_canais.add_edge(linha["canal_a"], linha["canal_b"], peso=int(linha["usuarios_comuns"]))
for linha in ler_csv("arestas_lives.csv"):
    if linha["plataforma"] == "kick":
        grafo_lives.add_edge((linha["canal_a"], linha["live_a"]), (linha["canal_b"], linha["live_b"]),
                            peso=int(linha["usuarios_comuns"]))

resultados = {"canais": resumir(grafo_canais), "lives": resumir(grafo_lives)}
figura, eixos = plt.subplots(2, 2, figsize=(10, 6))
for eixo, titulo, chave in zip(eixos.flat, ["Grau", "Tamanho dos componentes", "Distância no maior componente"],
                              ["graus", "componentes", "distancias_maior_componente"]):
    dados = resultados["lives"][chave]
    eixo.bar(dados.keys(), dados.values(), color="#245b83")
    eixo.set(xlabel=titulo, ylabel="Frequência")
eixos[1, 1].hist(list(nx.clustering(grafo_lives).values()), color="#245b83")
eixos[1, 1].set(xlabel="Clusterização local", ylabel="Lives")
figura.tight_layout()
figura.savefig(SAIDA / "estrutura_lives.pdf")
plt.close(figura)

figura, eixo = plt.subplots(figsize=(7, 6))
posicoes = nx.circular_layout(grafo_canais)
nx.draw_networkx(grafo_canais, posicoes, ax=eixo, node_color="#daedf6", node_size=2350,
                 width=[0.6 + 0.27 * dado["peso"]**0.5 for _, _, dado in grafo_canais.edges(data=True)],
                 font_size=9, edge_color="#507895")
nx.draw_networkx_edge_labels(grafo_canais, posicoes, nx.get_edge_attributes(grafo_canais, "peso"),
                             ax=eixo, font_size=8, rotate=False)
eixo.margins(.22)
figura.savefig(SAIDA / "rede_canais.pdf", bbox_inches="tight")
plt.close(figura)

textos = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
registros = {}
for caminho in sorted((BASE / "Resultados" / "Entradas_Analise" / "kick").rglob("pesquisa.json")):
    for registro in json.loads(caminho.read_text(encoding="utf-8-sig"))["lives"]:
        chave = (registro["channel"].casefold(), str(registro["stream_id"]))
        anterior = registros.get(chave)
        if anterior is None or registro.get("collected_at_utc", "") > anterior.get("collected_at_utc", ""):
            registros[chave] = registro
assert {(linha["canal"], linha["live"]): int(linha["mensagens"]) for linha in kick} == {
    chave: len(registro.get("chat", [])) for chave, registro in registros.items()
}, "Banco local e exportação de lives divergem."
for (canal, live), registro in registros.items():
    for mensagem in registro.get("chat", []):
        conta = mensagem.get("username", "").strip().casefold()
        texto = " ".join(mensagem.get("content", "").split()).casefold()
        if conta and conta != "kickbot" and texto:
            textos[canal][conta][texto][live] += 1


def categoria(conta, texto):
    if conta in {"botrix", "nightbot", "streamelements", "streamlabs"}:
        return "conta de serviço conhecida"
    if texto.startswith("!"):
        return "comando"
    if not any(letra.isalnum() for letra in re.sub(r"\[emote:[^\]]+\]", "", texto)):
        return "emote ou símbolo"
    return "texto a revisar"


cruzamentos = []
for a, b in combinations(sorted(textos), 2):
    contas = set(textos[a]) & set(textos[b])
    categorias = Counter()
    contas_por_categoria = defaultdict(set)
    exemplos = []
    recorrentes = set()
    contas_com_texto_comum = set()
    for conta in sorted(contas):
        for texto in sorted(set(textos[a][conta]) & set(textos[b][conta])):
            la, lb = textos[a][conta][texto], textos[b][conta][texto]
            classe = categoria(conta, texto)
            contas_com_texto_comum.add(conta)
            categorias[classe] += 1
            contas_por_categoria[classe].add(conta)
            if classe == "texto a revisar":
                if len(la) >= 2 and len(lb) >= 2:
                    recorrentes.add(conta)
                exemplos.append((len(la) + len(lb), min(len(la), len(lb)), texto, len(la), len(lb),
                                 sum(la.values()), sum(lb.values())))
    cruzamentos.append({
        "canais": [a, b],
        "contas_com_texto_nos_dois": len(contas_com_texto_comum),
        "contas_com_texto_em_duas_lives_por_canal": len(recorrentes),
        "pares_conta_texto": categorias,
        "contas_por_categoria": {classe: len(nomes) for classe, nomes in contas_por_categoria.items()},
        "exemplos": sorted(exemplos, reverse=True)[:8],
    })
resultados["cruzamentos"] = cruzamentos
resultados["grupos"] = {}
for nome, canais in {"referencia": {"gaules", "jukes", "yoda"},
                      "suspeita": {"kolerowz", "skygamessg", "vovo_smith"}}.items():
    grupo = [linha for linha in kick if linha["canal"] in canais]
    resultados["grupos"][nome] = {
        "mediana_duracao": median(float(linha["duracao_horas"]) for linha in grupo if linha["duracao_horas"]),
        "mediana_mensagens": median(int(linha["mensagens"]) for linha in grupo),
    }
resultados["janelas"] = Counter(linha["referencia"] for linha in ler_csv("janelas_10min.csv"))
(BASE / "Resultados" / "resultados.json").write_text(json.dumps(resultados, ensure_ascii=False, indent=2), encoding="utf-8")

