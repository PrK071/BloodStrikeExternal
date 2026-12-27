# Segurança dos adaptadores de memória

Esta revisão corrige falhas de integridade e gerenciamento de recursos nos
clientes de memória. O caminho Python de captura e observação usa
`SyscallProcessMemory` em `ExternalCore/__main__.py` e `ExternalCore/live.py`.
O painel C++ usa `sc::read_mem` em `native/rook.cpp`. O adaptador
`KernelProcessMemory` está isolado em `ExternalCore/km_memory.py` e não é
selecionado por essas entradas.

## Contratos revisados

| Componente | Comportamento |
| --- | --- |
| `km_memory.py` | Passa um ponteiro tipado para `ObjectName`, confere o tamanho da view e fecha a seção se a inicialização falhar. |
| `km_memory.py` | Limita cada pedido à área de dados de `0x3FFC00` bytes dentro da seção de `0x400000` bytes. |
| `km_memory.py` | Mantém um lock durante pedido e cópia da resposta. Aguarda `Status` final e `Command = 0` antes de aceitar outro pedido. Recusa sobrescrever um comando pendente. |
| `km_memory.py` | Após timeout, rejeita novos pedidos no mesmo processo porque o protocolo não tem identificador de pedido para distinguir uma resposta atrasada. Exige reinício do processo cliente. |
| `km_memory.py` | Desmonta a view e fecha o handle uma vez. Operações após `close()` falham, inclusive as vazias. Falhas de liberação podem ser tentadas novamente. |
| `syscall_memory.py` e `ntll_memory.py` | Abrem com direitos de consulta e leitura por padrão. Escrita exige `writable=True` e direitos adicionais. |
| `native/syscall_native.hpp` | Usa `SIZE_T` para a contagem devolvida por `NtReadVirtualMemory` em x64 e rejeita leitura incompleta. |
| `native/CMakeLists.txt` | Define `UNICODE` e `_UNICODE`, como o build MSVC existente. |

O lock da seção atua entre instâncias Python dentro de um mesmo processo. O
protocolo compartilhado com outros processos ainda depende de coordenação no
driver e nos demais clientes. Os testes de `km_memory.py` usam uma seção
simulada e não executam o driver.

## Verificação em 27/12/2026

No Windows x64 com Python 3.12.10, os 20 testes de
`tests/test_memory_adapters.py` passaram. Eles cobrem limites do buffer,
inicialização e limpeza, leitura após encerramento, disputa entre threads,
resposta atrasada e timeout. Nenhum deles acessa o jogo.

O painel C++ compilou em x64 Debug com MSVC 19.44.35230 e passou em
`Aeon.exe --self-test`. Esse autoteste inclui uma leitura exata da memória do
próprio processo pelo adaptador C++.

A suíte completa executou 172 testes e terminou com 6 falhas e 45 erros. A
execução anterior a este patch tinha 152 testes, 6 falhas e 45 erros. Os 20
testes novos passaram e nenhum resultado anterior mudou. O primeiro erro de
integração já presente no baseline foi
`expected one public target base, found 0`. O funcionamento do driver real,
a concorrência entre processos e o comportamento junto ao jogo seguem sem
validação nesta revisão.

## Reproduzir

Na raiz do repositório, com Python 3.12+ x64 no Windows:

```powershell
python -m unittest discover -s tests -p test_memory_adapters.py -v
python tools/run_tests.py --output-dir reports/tests
```

Para compilar o painel C++ em um terminal de desenvolvedor MSVC x64 com o
Windows SDK instalado:

```powershell
cmake -S native -B build/native -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Debug
cmake --build build/native
& .\build\native\Aeon.exe --self-test
```

O autoteste grava `self-test.json` ao lado do executável.
