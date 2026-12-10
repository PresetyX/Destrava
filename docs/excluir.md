# Agente Excluir

> Documentação técnica do **estado atual** do agente. A história (decisões, problemas, testes) fica no Google Docs.

## Objetivo

Exclui um evento do Google Agenda a partir do **ID**. Confere que o evento existe e não está cancelado, executa o escopo solicitado e devolve o resultado em JSON. **Não usa LLM** e não interpreta texto livre. Como a exclusão não tem volta, a **confirmação do usuário acontece antes** da chamada.

No chat, o Supervisor localiza o evento pelo título e data originais. Se mais de um evento corresponder, pede o horário de início antes de exibir a confirmação. Para uma ocorrência recorrente, pergunta por botões se o usuário não informar se quer excluir só aquela ocorrência, a série inteira ou aquela e as seguintes. Depois da escolha, ainda pede confirmação Sim/Não.

## Contrato

Arquivo `destrava/tools/excluir.py`.

| Função ou método | Entrada | Saída |
|---|---|---|
| `AgenteExcluir().executar_json(entrada)` | `{"id": "...", "escopo": "...", "inicio_original": "..."}` (`escopo` e `inicio_original` são opcionais; só `dict` é aceito) | dicionário `RespostaAgente` ([`contrato.md`](contrato.md)) |
| `excluir_evento_agenda(id_evento, *, id_calendario="primary", servico=None, escopo="ocorrencia", inicio_original=None)` | ID da ocorrência ou da série e escopo | `{"sucesso", "codigo", "id_evento", "mensagem"}`; no sucesso, também `titulo`, `inicio` e `escopo` |

Escopos:

| `escopo` | ID enviado | Resultado |
|---|---|---|
| `ocorrencia` | ID da instância selecionada | Exclui apenas essa ocorrência; é o padrão |
| `todas` | ID mestre da série | Exclui a série inteira |
| `esta_e_seguintes` | ID mestre da série e `inicio_original` | Trunca RRULE antes da ocorrência e remove RDATE dessa ocorrência em diante |

O início original deve vir de `originalStartTime` do Google, que identifica a instância mesmo se ela foi movida. Linhas EXDATE/EXRULE são preservadas. Regras RRULE com `COUNT` e recorrências que não podem ser truncadas com segurança retornam erro explícito, sem alteração.

Códigos de `excluir_evento_agenda`:

| `codigo` | Quando |
|---|---|
| `excluido` | Evento excluído |
| `id_invalido` | ID vazio ou que não é texto (o Google não é chamado) |
| `nao_encontrado` | O evento não existe, ou já está cancelado ou excluído |
| `sem_permissao` | O Google recusou a consulta ou a exclusão |
| `erro_google_calendar` | Outro erro HTTP da API |
| `erro_inesperado` | Falha fora da API (rede, por exemplo) |
| `escopo_invalido`, `inicio_original_invalido` | Escopo ou início original inválido |
| `recorrencia_invalida`, `recorrencia_nao_suportada` | A série não pode ser truncada com segurança |

### Saída em JSON

- Sucesso: `acao` = `evento_excluido` e `dados` contém `{"evento_id", "titulo", "escopo"}`. As três etapas ficam `ok`; só `google_calendar` tem `detalhe` (`{"evento_id"}`).
- Erro: `status` = `erro`, `acao` = `evento_nao_excluido` e `erro` = `{"tipo": <codigo>, "mensagem"}`. Com `id_invalido`, `validacao` vira `erro`; nos outros códigos, `validacao` fica `ok` e `google_calendar` vira `erro`.
- `periodo` é sempre `null`, inclusive no sucesso.

Etapas do `fluxo`: `validacao` / `google_calendar` / `conferencia`. A `conferencia` não faz uma checagem própria: a existência do evento é conferida antes da exclusão, no `google_calendar`.

## Quem chama

`AgenteSupervisor` no chat e `DELETE /calendar/events/{id}` (`backend/calendario.py`) no painel Agenda. O painel mantém o comportamento de excluir o ID solicitado; a escolha de escopo para séries é feita pelo chat. Ver [`supervisor.md`](supervisor.md) e [`api.md`](api.md).

## Dependências do core

- `google_client`: `get_service` com o escopo de **escrita** (`calendar`), `obter_evento` e `excluir_evento`.
- `config`: `ESCOPO_CALENDARIO`.

## Como testar

```
python -m pytest tests/test_excluir_recorrente.py tests/test_supervisor.py tests/test_chat_stream.py
```

Os testes simulam o Google, então não precisam de `credentials.json`.

## Limitações

- Não guarda memória entre pedidos.
- Exclui de verdade: exige o escopo de escrita e a confirmação do usuário antes da chamada.
- Não interpreta linguagem natural: precisa do ID do evento.
