
Análise e mineração de mídias digitais
Projeto final da disciplina CCF427 sobre engajamento automatizado em transmissões ao vivo da Kick e da Twitch. O repositório reúne os dados de chat coletados via StreamerStats, os scripts em Python e os materiais da apresentação. Na análise da Kick, os grafos conectam canais ou lives que compartilham contas. O peso de cada aresta é o número de contas em comum.
Materiais da entrega
Material	Acesso
Artigo	[Artigo em PDF](Artigo/Artigo_Analis%C3%A9%20de%20engajamentos%20automatizados%20em%20lives.pdf)
Slides	[Parte 1](Apresentacao/Willyan-4233-An%C3%A1lise%20de%20engajamentos%20automatizados%20em%20lives-%20parte%201.pdf) · [Parte 2](Apresentacao/Willyan-4233-An%C3%A1lise%20de%20engajamentos%20automatizados%20em%20lives-%20parte%202.pdf)
Vídeo	Pasta do vídeo no Google Drive · [Arquivo de links](Link%20do%20video%20e%20do%20drive.txt)
Dados da Kick	Exportações CSV
Dados da Twitch	Exportações CSV


Código
- [crawler_streamerstats.py](Codigo/crawler_streamerstats.py) e [crawler_autenticado.py](Codigo/crawler_autenticado.py) coletam dados do StreamerStats.
- [pesquisa_store.py](Codigo/pesquisa_store.py) cuida do armazenamento dos dados.
- [finalizar_analise.py](Codigo/finalizar_analise.py) usa NetworkX e Matplotlib para calcular métricas e gerar figuras dos grafos da Kick. Para executá-lo, é preciso ter lives.csv, arestas_canais.csv e arestas_lives.csv em Resultados/Tabelas/, pasta que falta na versão publicada.
Para consultar os parâmetros do coletor autenticado, instale Playwright e Chromium e execute na raiz do repositório: