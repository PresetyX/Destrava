# Agente Editar

> Documentação técnica do **estado atual** do agente. A história (decisões, problemas, testes) fica no Google Docs.

## Objetivo

Altera um evento existente do Google Agenda. Recebe o **ID** do evento e só os campos que mudam, em JSON, confere o evento no Google, aplica a alteração e devolve o evento atualizado em JSON. **Não usa LLM** e não interpreta texto livre: quem sabe qual é o evento (o painel Agenda do frontend) já manda o ID.

O Supervisor localiza o evento pelo título e data originais, mostra os dados da edição e só chama este agente depois de uma confirmação explícita ("sim"). Se mais de um evento corresponder, pede o horário de início antes de prosseguir. O painel Agenda também chama este agente diretamente após o usuário salvar o formulário.

## Contrato

Classe `AgenteEditar` em `destrava/tools/editar.py`, mesmo formato de resposta dos outros agentes ([`contrato.md`](contrato.md)).

| Método | Entrada | Saída |
|---|---|---|
| `executar_json(entrada)` | dict ou string JSON (`PedidoEdicao`) | dicionário `RespostaAgente` |

### Entrada

```json
{ "id": "abc123", "titulo": "Reunião com o time", "inicio": "2026-11-20T15:00", "fim": "2026-11-20T16:00", "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO"] }
```

| Campo | Regra |
|---|---|
| `id` | Obrigatório (texto não vazio) |
| `titulo` | Opcional; se vier, não pode ficar vazio |
| `inicio`, `fim` | Opcionais, mas **vêm juntos** e `inicio` deve ser anterior a `fim`. Sem fuso, valem no horário de `config.FUSO` |
| `descricao`, `local` | Opcionais |
| `recurrence` | Opcional; lista de linhas `RRULE`, `EXRULE`, `RDATE` ou `EXDATE`. `DTSTART` e `DTEND` não são permitidos. Campo ausente mantém a recorrência atual; lista vazia a remove |

Campos ausentes ficam como estão no Google (o agente envia só o que mudou). Sem nenhum campo para mudar, o Google não recebe PATCH e a resposta traz o evento como está.

Regras conferidas no Google, antes do PATCH:

- Evento cancelado ou excluído: erro (`LookupError`).
- Novo `inicio` no passado: erro (`ValueError`). Manter o horário atual de um evento que já passou (ex.: só trocar o título) continua permitido.

### Saída (sucesso)

`acao` = `evento_editado` e `dados.evento` com o evento atualizado, no formato do `evento_resumido`:

```json
{"evento": {"id": "abc123", "titulo": "Reunião com o time",
            "inicio": "2026-11-20T15:00:00-03:00", "fim": "2026-11-20T16:00:00-03:00",
            "link": "https://...", "descricao": "", "local": "",
            "meta": "...", "concluido": true, "tempo_gasto_minutos": 90}}
```

`descricao` e `local` vêm sempre (vazios se não houver); `meta`, `concluido` e `tempo_gasto_minutos` só quando existem no evento ([contrato.md, seção 5](contrato.md#5-marcas-gravadas-no-google-agenda)). `periodo` traz o início e o fim do evento.

| Etapa do `fluxo` | `detalhe` no sucesso |
|---|---|
| `validacao` | `{"evento_id", "campos"}` (campos do Google que mudam, ex.: `["end", "start"]`) |
| `google_calendar` | `{"evento_id"}` |
| `conferencia` | `{"periodo_confere": true/false}` quando o horário mudou; senão `null` |

### Saída (erro)

`status` = `erro` e `acao` = `evento_nao_editado`, com `erro` = `{"tipo", "mensagem"}`.

- Pedido inválido: não chama o Google; `erro.tipo` = `ValidationError` e a mensagem vem limpa (sem o prefixo `Value error,`).
- Falha no Google, evento cancelado ou mudança para o passado: `fluxo.meio` vira `erro` e `erro.tipo` é o nome da exceção. Aqui `periodo` fica `null` (diferente do Visualizar e do Criar).

## Funções auxiliares (conclusão de etapas)

`tools/editar.py` também guarda as funções usadas por `POST /calendar/events/{id}/concluir`:

| Função | O que faz |
|---|---|
| `e_tarefa_do_plano(evento)` | `True` se o título começa com `[Destrava]` ou se o evento tem `meta` |
| `tarefa_concluida(evento)` | `True` se o evento já tem `concluido = "true"` |
| `fracao_do_trabalho(evento)` | Quanto da etapa o evento cobre (`1.0` se não foi dividida), lido da descrição; `None` se não der para saber |
| `alteracao_de_conclusao(evento, minutos)` | Corpo do PATCH que grava `concluido` e `tempo_gasto_minutos`, preservando as outras propriedades privadas |
| `evento_resumido(evento)` | Converte o evento bruto do Google para o formato da saída |

## Quem chama

`AgenteSupervisor` no chat e `PUT /calendar/events/{id}` (`backend/calendario.py`) no painel Agenda do frontend. Ver [`supervisor.md`](supervisor.md) e [`api.md`](api.md).

## Dependências do core

- `google_client`: `get_service` com o escopo de **escrita** (`calendar`), `obter_evento` e `atualizar_evento`.
- `config`: `FUSO` e `ESCOPO_CALENDARIO`.
- `models`: `RespostaAgente`, `Fluxo`, `Etapa`, `Periodo`, `ErroInfo`.

## Como testar

```
python -m pytest tests/test_calendario_api.py tests/test_concluir_tarefa.py
```

Os testes simulam o Google, então não precisam de `credentials.json`.

## Limitações

- Não guarda memória entre pedidos.
- Altera a agenda de verdade: exige o escopo de escrita (`token_calendar.json`).
- Não interpreta linguagem natural: precisa do ID do evento.
