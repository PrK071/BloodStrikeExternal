# BloodStrikeExternal

Projeto de engenharia reversa e ferramentas de inspeção para estudar uma build específica do Blood Strike. O foco atual é análise estática, captura de dados e validação de um pipeline de visualização.

## Estado atual

- Captura de módulo e atores observada no menu em 01/11/2026.
- Pipeline de captura e visualização implementado, sem validação completa em partida.
- 20 testes novos dos clientes de memória passaram no Windows; o autoteste C++ também passou.
- A suíte completa continua com falhas preexistentes. O driver real e a detecção pelo jogo não foram avaliados.

## Tecnologias

C++ e Python, Windows x64, análise de PE e RTTI, inspeção de memória, testes automatizados e integração nativa.

## Documentação

- [Integração atual](INTEGRACAO-V7.md) — arquitetura, evidências e estado da implementação.
- [Segurança dos clientes de memória](MEMORY-CLIENT-SAFETY.md) — mudanças recentes e passos para reproduzir os testes.
- [Índice de evidências](StaticAnalysis/KNOWLEDGE-INDEX.md) — origem e limites dos símbolos e layouts.
- [Relatório da captura no menu](reports/live-10936-elevated/RESULTADO.md) — observações e limitações da captura.
- [Relatório de análise estática](StaticAnalysis/RELATORIO.md) — análise da build identificada.

Os resultados dependem da build analisada. Consulte cada relatório para datas, evidências e limitações. O funcionamento completo em partida não foi demonstrado.
