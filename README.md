Análise e mineração de mídias digitais
Recorrência de contas e mensagens em chats de transmissões ao vivo

Projeto prático da disciplina CCF427, da Universidade Federal de Viçosa (UFV), Campus Florestal. O trabalho investiga quais contas aparecem em mais de um canal e quais mensagens se repetem nos chats da Kick e da Twitch. Os dados foram coletados via StreamerStats.
Principais resultados
- A amostra reuniu 517 lives, 122.895 mensagens e 9.379 contas distintas.
- A análise da Kick usou grafos de canais e de lives. Uma aresta representa contas em comum entre dois canais ou duas transmissões.
- Skygamessg e Vovo_smith compartilharam 289 contas. Dessas, 147 enviaram pelo menos um texto idêntico nos dois canais e 13 repetiram algum texto elegível para revisão em pelo menos duas lives de cada canal.
- Saudações comuns apareceram entre as mensagens recorrentes. A cobertura desigual dos chats e os horários sem data completa limitaram a análise de sincronização e a atribuição de automação.
Arquivos da entrega
Arquivo ou pasta	Conteúdo
Willyan_4233.zip	Pacote com o artigo em PDF, as duas apresentações, os scripts e os dados coletados em CSV e SQLite.
Artigo_Final_Lives_Overleaf.zip	Projeto LaTeX editável com main.tex, figuras e dados resumidos.


Compilar o artigo no Overleaf
1. No Overleaf, selecione New Project → Upload Project e envie Artigo_Final_Lives_Overleaf.zip.
2. Selecione main.tex como documento principal e pdfLaTeX como compilador.
3. Clique em Recompile.
Consultar o código
Após extrair Willyan_4233.zip, consulte entrega_final/Codigo/. Os scripts crawler_streamerstats.py e crawler_autenticado.py tratam da coleta, pesquisa_store.py do armazenamento e finalizar_analise.py das métricas e dos grafos. A coleta autenticada usa Playwright e Chromium. A análise usa NetworkX e Matplotlib. O pacote do Overleaf também contém resultados.json, com o resumo dos resultados.

Autor: Willyan Guilherme Lima e Silva
