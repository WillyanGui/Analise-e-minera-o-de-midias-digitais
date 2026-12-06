# Entrega final da CCF427

| Pasta | Conteúdo |
|---|---|
| Artigo | ZIP importável no Overleaf e fontes LaTeX com dados resumidos e figuras. |
| Apresentacao | Slides locais em PowerPoint, com o grafo de canais no slide 5. |
| Codigo | Coletor StreamerStats, armazenamento e script da análise final. |
| Dados_Coletados | Versões em SQLite e CSV, organizadas por plataforma e canal. |
| Resultados | Métricas consolidadas e tabelas usadas na análise. |

Para reproduzir os resultados, instale NetworkX e Matplotlib no ambiente Python e execute `python Codigo/finalizar_analise.py` a partir desta pasta. O script atualiza as duas figuras da rede em `Artigo/Fontes/figuras` e as métricas em `Resultados/resultados.json`.

Para executar o coletor autenticado, instale Playwright e Chromium. Consulte `python Codigo/crawler_autenticado.py --help` para ver os parâmetros. A sessão autenticada deve ser obtida pelo próprio operador.



A pasta Dados_Coletados/SQLite reúne os bancos originais. A pasta Dados_Coletados/CSV reúne as exportações originais e seus arquivos auxiliares, com as subpastas por_live e analises conforme existiam na coleta. Os JSONs usados pelo script de análise também estão em Resultados/Entradas_Analise.
