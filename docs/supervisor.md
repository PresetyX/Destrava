# Supervisor

> Documentação técnica do **estado atual** do agente. A história (decisões, problemas, testes) fica no Google Docs.

## Objetivo

O Supervisor é a porta de entrada do chat. Ele recebe o pedido em texto livre, usa o LLM (Ollama) para entender o que o usuário quer e chama os agentes da agenda. Nada é criado sem a confirmação ("sim" ou "não") do usuário. Código: `destrava/agents/supervisor.py`; prompt: `destrava/prompts/supervisor.py`.

## O que ele faz hoje

| Pedido | Ação (`acao`) | O que acontece |
|---|---|---|
| Consultar a agenda ("o que tenho livre?" / "o que tenho agendado?" / "há conflitos?") | `visualizar` | Escolhe horários livres, eventos marcados ou sobreposições conforme o pedido; uma data sem horário consulta o dia inteiro |
| Criar um ou mais eventos | `criar` | A LLM interpreta linguagem natural e retorna a recorrência em RRULE; o Supervisor valida frequência, dias, intervalo e data final antes de criar. Para lotes, mostra um cartão editável com data e horário de cada evento, em sequência; eventos recorrentes também mostram o resumo da repetição |
| Editar um ou mais eventos | `editar` | Localiza cada evento pelo título e data originais e mostra, em sequência, um cartão com a data e duração atuais e as alterações propostas. A recorrência pode ser alterada com linhas RFC 5545 |
| Excluir um ou mais eventos | `excluir` | Localiza cada evento pelo título e data originais e pede confirmação individual mostrando data e duração. Para ocorrências recorrentes, pergunta por botões se o escopo não foi informado e mostra o escopo no cartão |
| Pedido de projeto | `planejar` | O Supervisor não planeja: devolve `status: "indisponivel"` com `acao: "planejar"`, e quem chamou encaminha o texto ao Planejador (no chat web, `backend/chat.py` emite `pedir_projeto`; no `cli.py`, a opção 5 chama o fluxo da opção 4). O agendamento do plano usa `preparar_agendamento` e `confirmar_agendamento` (abaixo), pelas rotas `POST /projetos/agendar` e `/confirmar` ou pela CLI |
| Pedido incompleto | `esclarecer` | Devolve uma pergunta ao usuário |
| Fora do escopo | `fora_escopo` | O Supervisor responde "Não entendi. Você quer criar um evento, visualizar sua agenda ou planejar um projeto?" e a próxima mensagem segue o roteamento normal |

O Supervisor interpreta só a **última mensagem** (sem histórico) e guarda **uma** confirmação pendente por vez (`evento_pendente`, `operacao_pendente`, `lote_pendente` ou `cronograma_pendente`), além de um esclarecimento de escopo pendente para exclusão recorrente (`exclusao_recorrente_pendente`). Edição e exclusão exigem título e data de início originais; se houver mais de um evento com o mesmo título na data, o usuário informa também o horário de início. Lotes apresentam um cartão por evento, em sequência; cancelar um cartão pula somente aquele evento. Se alguma mutação falhar, as demais continuam e a resposta final informa sucessos, falhas e itens não confirmados. Para visualizar conflitos, ele lista os eventos envolvidos e o intervalo de sobreposição. Por isso o backend mantém uma instância por processo, com lock: uso local, uma pessoa por backend.

## Resposta

Dicionário com `status`, `acao`, `mensagem` e, quando há, `dados`. No agendamento de planos vem também `classificacao`; na edição ambígua (vários eventos com o mesmo título e horário), `encerrar_conversa: true`. O formato completo de `dados` em cada caso, o JSON esperado do LLM e o contrato do agendamento estão em [`contrato.md`, seção 3](contrato.md#3-supervisor). Valores de `status`:

| `status` | Significado |
|---|---|
| `sucesso`, `parcial` | Executado (`parcial`: alguns eventos do lote foram cancelados ou falharam; ou parte de um plano foi criada) |
| `confirmacao` | Aguardando "sim" ou "não" |
| `esclarecimento` | Faltou informação; `mensagem` traz a pergunta e, quando aplicável, `quick_replies` com as opções de botões |
| `cancelado` | O usuário respondeu "não"; nada foi criado |
| `indisponivel` | O Supervisor não faz essa ação pelo texto (`planejar`, `fora_escopo`), ou a edição é ambígua e deve ir para o painel (`encerrar_conversa`) |
| `erro` | Falha ou pedido inválido; nada foi criado |

## Prazo

O prazo é lido do texto do pedido por `destrava/core/prazo.py` (`interpretar_prazo`), sem LLM: `20/12`, `20/12/2026`, `2026-12-20`, `20 de dezembro`, `até amanhã`, `depois de amanhã`, `tenho uma semana`, `em 3 meses`, `daqui a 10 dias`, `semana que vem`, `fim do mês`, `até sexta`. Data inexistente (31/02) é erro; prazo que já passou é recusado pela API.

## Agendamento do plano

Fluxo de `preparar_agendamento` e `confirmar_agendamento`:

1. Consulta os horários livres até o prazo (agente Visualizar) e respeita o sono da conta (`config.HORARIO_DORMIR` e `HORARIO_ACORDAR`, ou o que a conta definiu no onboarding).
2. `core/encaixe_pomodoro.py` encaixa **todas** as tarefas nos horários livres, sem criar nada. Cada tarefa vale `story_points × MINUTOS_POR_STORY_POINT` de trabalho (60 min por padrão, ou o tempo calibrado da conta). Sempre sobram pelo menos **2 h livres por dia** (`config.MINIMO_LIVRE_DIA`). O encaixe é em **ordem livre**: uma etapa só começa quando todas as suas `dependencias` terminaram, e em cada brecha entra, entre as liberadas e na ordem do plano, a primeira que cabe inteira (detalhes em [`contrato.md`](contrato.md), seção 3.5). Tarefas sem nenhum campo de dependência ficam em fila, como antes.
3. Classificação do prazo:

| `classificacao` | Quando | Resultado |
|---|---|---|
| `tranquilo` | Cabe **com** Pomodoro (foco de 25 min, pausa de 5, pausa longa de 15 a cada 4 ciclos; `core/pomodoro.py`) | Prévia com os eventos e as sessões de foco |
| `corrido` | Só cabe **sem** Pomodoro | Prévia sem pausas |
| `impossivel` | Não cabe nem sem Pomodoro | Nenhum evento; a resposta traz `minutos_faltantes_minimos` |

4. A prévia fica em `cronograma_pendente`. Só o "sim" (`confirmar_agendamento(True)`) cria os eventos: antes de criar o primeiro, o Supervisor confere de novo se **todos** os horários continuam livres, e confere outra vez antes de cada criação. Se algo falhar no meio (horário ocupado, erro do Google ou horário gravado diferente do pedido), a resposta é `parcial` com os eventos já criados. "Não" descarta a prévia. Um segundo "sim" não repete a criação.

As tarefas recebidas são validadas por `TarefaPlanejador`: só `etapa` (inteiro ≥ 0) e `titulo` são obrigatórios; `objetivo`, `entregaveis`, `demonstracao`, `dependencias` (lista de etapas anteriores; o formato antigo `dependencia` é convertido), `story_points` e `tempo_estimado_minutos` entram na descrição do evento. Uma dependência de etapa posterior ou inexistente devolve `status: "erro"`. Campos extras são recusados.

## Dependências

- `tools/visualizar.py`, `tools/criar.py`, `tools/editar.py`, `tools/excluir.py`, `agents/planejador.py` (`PedidoNaoEntendido`).
- `core/llm_client.py` (`perguntar`, `extrair_json`), `core/prazo.py`, `core/encaixe_pomodoro.py`, `core/dependencias.py`, `core/pomodoro.py`, `core/config.py`.
- Quem chama: `backend/chat.py` ([`api.md`](api.md)).

## Como testar

```
python -m pytest tests/test_supervisor.py tests/test_supervisor_agendamento.py tests/test_supervisor_contato_planejamento.py tests/test_prazo.py tests/test_chat_stream.py tests/test_agendar_projeto_api.py
```

Os testes simulam o Google e o Ollama. Scripts manuais (precisam do Ollama): `python -m scripts.teste_supervisor_real`, `teste_supervisor_planejador`, `teste_supervisor_agendamento`, `teste_supervisor_periodos`, `teste_classificacao_prazo`.

## Limitações

- Não guarda histórico nem mais de uma confirmação pendente.
- Edição e exclusão localizam pelo título e data informados; correspondências incertas pedem esclarecimento, nunca executam automaticamente.
- A exclusão “esta e as seguintes” encurta RRULE e filtra RDATE na série; regra com `COUNT` é recusada explicitamente para evitar alterar a série de forma incorreta.
- Para eventos em várias datas, o chat confirma cada evento no seu próprio cartão e emite uma ação de agenda por evento concluído após o lote. Uma recorrência semanal com vários dias começa na primeira ocorrência listada na data inicial ou depois dela.
- A RRULE estruturada pela LLM tem prioridade sobre o parser determinístico, que continua como fallback. O Supervisor rejeita campos não suportados e gera o `UNTIL` canônico a partir da data final informada, incluindo o dia inteiro no fuso local.
- O LLM pequeno pode errar a interpretação: depois da interpretação, o Supervisor valida por código (`PedidoCriacao`, data futura, horário de sono e agenda livre) e sempre pede confirmação antes de criar.
